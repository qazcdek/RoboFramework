"""실전 연결을 만드는 하나와, 진짜 파일로 이은 허가·계좌의 짝·장부의 단위 테스트. 증권사는 가짜이고 키는 지어낸 것이다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import ast
import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from roboframework.broker import AccountMode, BrokerError, DayOrder, Order, OrderRequest, OrderSide, OrderStatus, OrderType
from roboframework.broker.kis_live import LIVE_ORDER_CALLS, KisLiveBroker, LiveOrderRefusedError
from roboframework.broker.kis_orders import DuplicateOrderError
from roboframework.experiments import PortfolioChoice
from roboframework.market import AssetClass, Instrument, Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.secrets import LIVE_ORDER_NAMES, SecretPaths, SecretStore, load_key
from roboframework.trading import OrderJournal, live_ledger
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import CHANGED_BY, AutoSwitchError, set_auto_switch, turn_on_live_switch
from roboframework.trading.bundle_sources import read_target_bundle
from roboframework.trading.fills import unknown_day_orders
from roboframework.trading.live_access import LiveAccess
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_guard import LiveGuard
from roboframework.trading.live_stop import LiveStop
from roboframework.trading.live_permit import CONFIRMATIONS, account_check, read_permit, record_account, write_permit
from roboframework.trading.live_release import LIVE_ORDERS_RELEASED, LIVE_RELEASE
from roboframework.trading.open_broker import open_broker
from roboframework.trading.prices import MarketView

NUMBER = "98765432-01"
MADE = datetime(2026, 12, 23, 0, 0, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
SOURCES = Path(__file__).parents[4] / "src"
ANSWERS = Path(__file__).parents[1] / "broker" / "fixtures"
CONSTANT = "roboframework.trading.live_release.LIVE_ORDERS_RELEASED"
FROM_ENV = KisLiveBroker.from_env  # live fixture가 바꾸기 앞의 것
CANCEL_PATH = next(path for _, tr_id, path in LIVE_ORDER_CALLS if tr_id.endswith("0013U"))


def _allocation(trial: int = 7) -> dict[str, object]:
    choices = {
        name: {**PortfolioChoice(strategy=strategy).resolved(), "candidate_id": None}
        for name, strategy in (("a", "low_volatility"), ("b", "market_wide"))
    }
    setting = {"rule": "equal_weight", "values": {}, "rebalance_days": 5 + trial, "settings_days": 60, "setting_id": None, "predictions": None}
    return {"rule": "equal_weight", "trial": trial, "fingerprint": None, "weights": {"a": "0.5", "b": "0.5"},
            "choices": choices, "rule_setting": setting}  # fmt: skip


@pytest.fixture
def live(make_world, targets, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """키, 허가(ask), 장부, 가리키는 파일을 진짜 파일로 갖춘 빈 실전 계좌. 실전 구현만 가짜로 바꾼다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    world = make_world("live", "live", AccountMode.LIVE)
    world.paths.folder.chmod(0o700)
    world.broker.positions = {}
    folders = {name: tmp_path / name for name in ("permit", "ledger", "pointer", "secrets")}
    for folder in folders.values():
        folder.mkdir(mode=0o700)
    world.env |= {
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(folders["secrets"] / "key"),
        "ROBOFRAMEWORK_SECRETS_FILE": str(folders["secrets"] / "store.json"),
        "ROBOFRAMEWORK_LIVE_PERMIT_DIR": str(folders["permit"]),
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(folders["ledger"]),
        "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(folders["pointer"]),
    }
    secrets = SecretPaths.from_env(world.env)
    world.keys = lambda number=NUMBER: SecretStore(secrets).replace_all(
        dict(zip(LIVE_ORDER_NAMES, ("made-up-key", "made-up-secret", number), strict=True))
    )
    world.keys()
    world.key = load_key(secrets.key_file)
    world.folders, world.made = folders, []

    def permit(level: PermitLevel = PermitLevel.READ, number: str = NUMBER) -> None:
        write_permit(
            folders["permit"], level=level, check=account_check(number, world.key), max_account_value=Decimal(12_000_000),
            until=date(2027, 1, 20), release=LIVE_RELEASE, image="sha256:" + "a" * 64, reason="시험", at=MADE,
            confirmed=[{"name": name, "at": MADE.isoformat(), "note": "봄"} for name in CONFIRMATIONS[level]],
        )  # fmt: skip

    world.permit = permit
    permit()
    named = {"account": "live", "experiment_id": "1" * 64, "chosen_by": "user"}
    world.targets = lambda **changes: targets(**(named | {"allocation": _allocation()} | changes))

    def enter(bundle: object, at: datetime = datetime(2026, 12, 20, tzinfo=UTC), first_day: date = date(2026, 12, 21)) -> None:
        document = {"account": "live", "what": "made up"}
        why = {"reason": "그만둠"} if bundle is None else {"month": "2026-11"}
        change = live_ledger.plan_change(
            folders["ledger"], bundle=bundle, first_day=first_day, pointer=live_ledger.pointer_digest(document), by="command", at=at, **why
        )
        (folders["pointer"] / "current.json").write_text(json.dumps(document | {"planned": change.sha256}), encoding="utf-8")
        live_ledger.enter_change(folders["ledger"], change.number, at=at)

    world.enter = enter
    live_ledger.open_ledger(folders["ledger"], at=datetime(2026, 12, 1, tzinfo=UTC))
    world.day = world.targets()
    enter(read_target_bundle(json.loads(Path(world.day).read_text(encoding="utf-8")), world.paths, None))

    def make(**options: object) -> object:
        world.made.append(options)
        return world.broker

    monkeypatch.setattr("roboframework.broker.kis_live.KisLiveBroker.from_env", make)
    world.go = lambda *command: world.run(*command, own_broker=False, inputs=False)
    return world


def _order(broker_id: str, day: datetime = MADE) -> DayOrder:
    request = OrderRequest(
        instrument=ALPHA, side=OrderSide.BUY, quantity=Decimal(1), order_type=OrderType.MARKET, client_order_id=f"app-{broker_id}"
    )
    return DayOrder(
        order=Order(order_id=broker_id, request=request, status=OrderStatus.CANCELLED, filled_quantity=Decimal(0), submitted_at=day)
    )


def test_the_first_look_and_a_dry_run(live) -> None:
    """빈 계좌를 받아들이고 시험 회차까지 간다. 키는 한 번에 넘기고 주문은 없다. 회차마다 새로 만든다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    assert live.go("adopt") == 0
    record = json.loads(live.paths.account_file.read_text(encoding="utf-8"))
    assert record["account"] == "live" and record["account_check"] == account_check("98765432", live.key)
    assert "98765432" not in live.paths.account_file.read_text(encoding="utf-8")
    assert live.go("run", "--targets", live.day, "--dry-run") == 0
    assert live.go("fills") == 0
    assert live.go("run", "--targets", live.day) == 1  # read 허가는 주문하지 못한다
    assert live.last()["status"] == "live_refused"
    assert live.broker.placed == [] and all(made["allow_live"] is True for made in live.made)
    assert all(made["order_journal_path"] == live.paths.live_orders_file for made in live.made)
    assert [live.made[0]["lookup"](name) for name in LIVE_ORDER_NAMES] == ["made-up-key", "made-up-secret", NUMBER]


def test_without_a_permit_the_keys_are_not_read(live, capsys, monkeypatch) -> None:
    """허가가 없거나, 깨졌거나, 폴더를 정하지 않았으면 키를 읽지 않고 연결도 만들지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr("roboframework.trading.open_broker.read_live_order_keys", lambda environ: pytest.fail("read"))
    place = live.folders["permit"] / "live-permit.json"

    def refused() -> None:
        for command in (("adopt",), ("fills",), ("run", "--targets", live.day, "--dry-run")):
            assert live.go(*command) == 1
            assert "쓸 수 있는 실전 허가가 없어" in capsys.readouterr().err

    place.write_text("{", encoding="utf-8")
    refused()
    place.unlink()
    refused()
    del live.env["ROBOFRAMEWORK_LIVE_PERMIT_DIR"]
    refused()
    assert live.made == [] and live.journal() == b"" and not live.paths.account_file.exists()
    # 명령을 거치지 않고 바로 불러도 같다.
    for access in (None, LiveAccess(live.paths, live.env, lambda: MADE)):
        with pytest.raises(LivePermitError):
            open_broker(live.paths, MarketView(last_day=date(2026, 12, 23)), live.env, access)
    live.env["ROBOFRAMEWORK_LIVE_PERMIT_DIR"] = str(live.folders["permit"])
    live.permit()
    late = LiveAccess(live.paths, live.env, lambda: datetime(2027, 1, 21, tzinfo=UTC), is_adopting=True)
    with pytest.raises(LivePermitError, match="2027-01-20"):
        open_broker(live.paths, MarketView(last_day=date(2026, 12, 23)), live.env, late)


def test_keys_of_another_account_are_refused(live, capsys) -> None:
    """허가, account.json, 키 가운데 하나만 다른 계좌의 것이어도 연결을 만들지 않는다. 글에 번호가 없다.

    @doc: knowledge/semantic/design/EngineLive.md#42-틀린-계좌로-주문하는-길을-막는-검사
    """
    live.keys("11112222")
    assert live.go("adopt") == 1 and live.made == [] and not live.paths.account_file.exists()
    live.keys()
    assert live.go("adopt") == 0
    made = len(live.made)
    live.keys("11112222")
    assert live.go("run", "--targets", live.day) == 1
    assert live.last()["status"] == "wrong_account" and live.last()["run_id"] is None
    assert live.go("fills") == 1 and live.go("adopt") == 1
    live.permit(number="11112222")  # 키와 허가가 함께 바뀌어도 account.json이 막는다
    preview = live.folders["secrets"] / "preview.json"
    preview.write_text("앞의 것", encoding="utf-8")
    assert live.go("run", "--targets", live.day, "--dry-run", "--preview-out", str(preview)) == 1 and not preview.exists()
    live.keys()
    live.permit()
    live.env["KIS_LIVE_ORDER_APP_KEY"] = "leaked"
    assert live.go("run", "--targets", live.day) == 1
    del live.env["KIS_LIVE_ORDER_APP_KEY"]
    live.paths.account_file.unlink()
    for command in (("adopt",), ("run", "--targets", live.day, "--dry-run")):
        assert live.go(*command) == 1  # 받아들인 기록이 있는데 짝이 없으면 다시 만들지 않는다
    assert len(live.made) == made and not live.paths.account_file.exists()
    shown = "".join(capsys.readouterr())
    assert not any(text in shown for text in ("11112222", "98765432", "leaked", "made-up"))


def test_the_first_adoption_needs_an_empty_account(live) -> None:
    """보유가 있으면 거절하고 아무것도 남기지 않는다. 짝만 만들고 끊긴 첫 받아들이기는 이어진다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    live.broker.positions = {ALPHA: Decimal(1)}
    assert live.go("adopt") == 1 and live.journal() == b"" and not live.paths.account_file.exists()
    live.broker.positions = {}
    record_account(live.paths.account_file, account_check(NUMBER, live.key))
    assert live.go("adopt") == 0


def test_more_stocks_than_recorded_are_asked_one_by_one(live, monkeypatch, capsys) -> None:
    """그 뒤의 받아들이기는 기록보다 많은 종목마다 묻는다. 줄어든 것은 묻지 않고, 터미널이 아니면 거절이다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    assert live.go("adopt") == 0
    before = live.journal()
    live.broker.positions = {ALPHA: Decimal(3), BETA: Decimal(5)}
    assert live.go("adopt") == 1 and live.journal() == before
    asked: list[str] = []
    answers = iter(["팔아도 됨", "확인"])
    monkeypatch.setattr("roboframework.trading.terminal.ask", lambda question: asked.append(question) or next(answers))
    assert live.go("adopt") == 1 and len(asked) == 2 and live.journal() == before
    monkeypatch.setattr("roboframework.trading.terminal.ask", lambda question: "팔아도 됨")
    assert live.go("adopt") == 0 and "000001: 계좌에 3주, 기록에 0주" in capsys.readouterr().out
    monkeypatch.setattr("roboframework.trading.terminal.ask", lambda question: pytest.fail("asked"))
    live.broker.positions = {ALPHA: Decimal(2), BETA: Decimal(5)}
    assert live.go("adopt") == 0


def test_targets_of_another_bundle_are_refused(live) -> None:
    """장부의 묶음, 가리키는 파일, 목표가 하나라도 다르거나 모르면 부르기 앞에 멈춘다. 현금이면 종목이 없어야 한다.

    @doc: knowledge/semantic/design/EngineLive.md#42-틀린-계좌로-주문하는-길을-막는-검사
    """
    assert live.go("adopt") == 0
    reads, before = live.broker.reads, live.journal()
    pointer, ledger = live.folders["pointer"] / "current.json", live.folders["ledger"] / live_ledger.LEDGER_FILE_NAME

    def refused(path: str, why: str) -> None:
        assert live.go("run", "--targets", path, "--dry-run") == 1
        assert live.go("run", "--targets", path) == 1
        assert live.last()["status"] == "wrong_account" and why in live.last()["message"]
        assert live.broker.reads == reads and live.journal() == before

    refused(live.targets(allocation=_allocation(8)), "not of the bundle")
    refused(live.targets(experiment_id="2" * 64), "not of the bundle")
    unsaid = {name: value for name, value in _allocation().items() if name != "choices"}
    refused(live.targets(allocation=unsaid), "not of the bundle")  # 같은지 정할 수 없는 것도 다른 것이다
    refused(live.targets(allocation=None), "bundle of the targets is unknown")
    for path in (pointer, ledger):
        kept = path.read_text(encoding="utf-8")
        path.write_text(kept.replace("made up", "changed") if path is pointer else kept[:-20], encoding="utf-8")
        refused(live.day, "live policy pointer" if path is pointer else "live ledger is unknown")
        path.unlink()
        refused(live.day, "unknown")
        path.write_text(kept, encoding="utf-8")
    assert live.go("run", "--targets", live.day, "--dry-run") == 0
    reads = live.broker.reads

    live.enter(None, at=datetime(2026, 12, 22, tzinfo=UTC), first_day=date(2026, 12, 23))
    refused(live.day, "holds cash")
    assert live.go("run", "--targets", live.targets(target={"weights": [], "cash": "1"}), "--dry-run") == 0
    reads = live.broker.reads
    live.enter(None, at=datetime(2026, 12, 23, tzinfo=UTC), first_day=date(2026, 12, 28))
    refused(live.targets(target={"weights": [], "cash": "1"}), "starts on 2026-12-28")


def test_orders_of_the_day_are_matched_with_the_journal(live) -> None:
    """번호, 종목, 방향, 수량, 날이 모두 같은 것만 우리 주문이다. 앱에서 낸 정정과 취소는 새 번호라 모르는 주문이다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    assert live.go("adopt") == 0
    assert live.run("run", "--targets", live.day) == 0
    records = OrderJournal(live.paths.folder).records()
    today, (ours,) = date(2026, 12, 24), live.broker.day_orders
    assert unknown_day_orders(records, [ours], today) == () == unknown_day_orders(records, [], today)
    request = ours.order.request
    others = [
        replace(ours, order=replace(ours.order, **change))
        for change in (
            {"order_id": "B2"},
            {"request": replace(request, instrument=BETA)},
            {"request": replace(request, side=OrderSide.SELL)},
            {"request": replace(request, quantity=request.quantity + 1)},
        )
    ]
    cancel = replace(_order("APP1"), original_order_id=ours.order.order_id)
    assert unknown_day_orders(records, [others[0], ours, cancel], today) == (others[0], cancel)
    for other in others:
        assert unknown_day_orders(records, [other], today) == (other,)
    assert unknown_day_orders(records, [ours], date(2026, 12, 23)) == (ours,)


@pytest.mark.parametrize("trying", [True, False])
def test_unknown_orders_of_the_day_stop_the_run(live, trying: bool, capsys) -> None:
    """다 읽지 못한 것도 0건으로 보지 않는다. 시험 회차도 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    assert live.go("adopt") == 0
    live.broker.fail_day_orders = True
    assert live.run("run", "--targets", live.day, *(["--dry-run"] if trying else [])) == 1
    assert "broker_error" in capsys.readouterr().out and live.broker.placed == []
    live.broker.fail_day_orders, live.broker.day_orders = False, [_order("APP1")]
    assert live.run("run", "--targets", live.day, "--dry-run") == (1 if trying else 0)
    shown = capsys.readouterr().out
    assert ("1 orders today are not in the journal: APP1" in shown) is trying  # 앞의 회차가 그날의 한 번을 썼다


@pytest.mark.parametrize("error", [KeyError("비밀 답"), RuntimeError("비밀 답"), TypeError("비밀 답")])
def test_any_failure_of_the_orders_of_the_day_leaves_a_result(live, error: Exception, capsys) -> None:
    """BrokerError가 아닌 오류도 BROKER_ERROR로 결과 파일에 남고 주문은 없다. 오류의 글은 종류만 남긴다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    assert live.go("adopt") == 0
    live.broker.fail_day_orders = error
    assert live.run("run", "--targets", live.day) == 1
    assert live.last()["status"] == "broker_error" and type(error).__name__ in live.last()["message"]
    assert live.broker.placed == [] and "비밀 답" not in json.dumps(live.last(), ensure_ascii=False) + "".join(capsys.readouterr())


def test_an_unknown_order_stops_a_real_run_before_any_order(live) -> None:
    """앱에서 낸 주문이 있는 날의 회차는 주문하지 않고, 그날의 한 번을 쓴다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    assert live.go("adopt") == 0
    live.broker.day_orders = [_order("APP1")]
    assert live.run("run", "--targets", live.day) == 1
    assert live.last()["status"] == "reconcile_stopped" and live.broker.placed == []
    assert OrderJournal(live.paths.folder).view().runs == {"2026-12-24-daily": "reconcile_stopped"}


@pytest.mark.parametrize("change", ["none", "revoked", "other", "pair"])
def test_the_files_are_read_again_before_each_order(live, change: str, monkeypatch) -> None:
    """진짜 파일로 이은 회차가 주문마다 허가와 짝을 새로 읽는다. 첫 주문 뒤에 바뀌면 남은 주문을 내지 않는다.

    실전 구현에는 주문이 없으므로 가짜 증권사가 받는다. 팔기만 하는 허가와 현금 장부라 승인은 묻지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    assert live.go("adopt") == 0
    live.broker.positions = {ALPHA: Decimal(10), BETA: Decimal(10)}
    monkeypatch.setattr("roboframework.trading.terminal.ask", lambda question: "팔아도 됨")
    assert live.go("adopt") == 0
    live.enter(None, at=datetime(2026, 12, 22, tzinfo=UTC), first_day=date(2026, 12, 23))
    live.permit(PermitLevel.SELL)

    def after_the_first(request: OrderRequest) -> None:
        if change == "revoked":
            assert live.run("live", "revoke") == 1  # 터미널이 아니면 명령으로도 못 지운다
            (live.folders["permit"] / "live-permit.json").unlink()
        elif change == "other":
            live.permit(PermitLevel.SELL, "11112222")
        elif change == "pair":
            live.paths.account_file.unlink()

    live.broker.on_place = after_the_first
    code = live.go("run", "--targets", live.targets(target={"weights": [], "cash": "1"}))
    if change == "none":
        assert code == 0 and [order.side for order in live.broker.placed] == [OrderSide.SELL] * 2
    else:
        assert code == 1 and len(live.broker.placed) == 1 and live.last()["status"] == "live_refused"


def test_paper_refuses_the_folder_of_the_live_account(make_world, targets) -> None:
    """모의 명령은 account.json이 있는 폴더에 쓰지 않는다. 끄기와 보기는 된다. 모의 폴더에는 이 파일이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    world = make_world("paper")
    world.begin()
    assert not world.paths.account_file.exists()
    world.paths.account_file.write_text("{}", encoding="utf-8")
    before = world.journal()
    for command in (("adopt",), ("run", "--targets", targets()), ("fills",), ("transfer", "--amount", "5"), ("auto", "on")):
        assert world.run(*command) == 1
    assert world.journal() == before and world.broker.placed == []
    assert world.run("auto", "off") == 0 and world.run("status") == 0


def test_paper_is_made_as_before(make_world, monkeypatch) -> None:
    """이름이 비었거나 paper면 모의 구현을 같은 인자로 만든다. 허가는 보지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    made = []
    monkeypatch.setattr("roboframework.broker.kis.KisPaperBroker.from_env", lambda **options: made.append(options))
    market = MarketView(last_day=date(2026, 12, 23))
    for name in (None, "paper"):
        world = make_world("paper", name)
        open_broker(world.paths, market, world.env)
    wanted = {"token_path": world.paths.token_file, "order_journal_path": world.paths.broker_orders_file,
              "instrument_for": market.instrument_for}  # fmt: skip
    assert made == [wanted, wanted]


def test_broken_keys_do_not_show_values(live, capsys) -> None:
    """번호의 꼴이 틀리거나 키가 빠지면 이름만 말하고 멈춘다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    live.keys("12-34")
    assert live.go("adopt") == 1
    SecretStore(SecretPaths.from_env(live.env)).delete(LIVE_ORDER_NAMES[1])
    assert live.go("adopt") == 1
    shown = capsys.readouterr().err
    assert BrokerError.__name__ in shown and LIVE_ORDER_NAMES[1] in shown
    assert "12-34" not in shown and "made-up" not in shown and live.made == []


# ---- 주문마다의 허가 ----------------------------------------------------------------------


@pytest.fixture
def ordering(live, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """진짜 실전 구현을 open_broker로 만들고 HTTP만 가짜로 잇는다. 상수는 이 시험 안에서만 푼다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(CONSTANT, True)
    today = SimpleNamespace(now=datetime(2026, 12, 24, 0, 30, tzinfo=UTC))
    requests: list[HttpRequest] = []
    before: list[Callable[[], None]] = []

    def http(request: HttpRequest) -> HttpResponse:
        requests.append(request)
        while before:
            before.pop()()
        path = urlsplit(request.url).path
        if path == "/oauth2/tokenP":
            answer = {"access_token": "TOKEN-1", "access_token_token_expired": "2027-12-25 15:00:00"}
            return HttpResponse(status=200, body=json.dumps(answer).encode())
        name = {CANCEL_PATH: "order_cancel.json"}.get(path, "order_cash.json")
        text = (ANSWERS / (name if request.method == "POST" else "daily_orders.json")).read_text(encoding="utf-8")
        return HttpResponse(status=200, body=text.replace("SOR", "KRX").encode())

    def make(**options: object) -> KisLiveBroker:
        return FROM_ENV(**options, http=http, clock=lambda: today.now, monotonic=lambda: 0.0, sleep=lambda seconds: None)

    monkeypatch.setattr("roboframework.broker.kis_live.KisLiveBroker.from_env", make)
    record_account(live.paths.account_file, account_check(NUMBER, live.key))

    def connect(*, is_adopting: bool = False) -> KisLiveBroker:
        access = LiveAccess(live.paths, live.env, lambda: today.now, is_adopting=is_adopting)
        return open_broker(live.paths, MarketView(last_day=date(2026, 12, 23)), live.env, access)

    def sent() -> list[str]:
        return [r.headers["tr_id"][-5:] for r in requests if r.method == "POST" and "tr_id" in r.headers]

    return SimpleNamespace(live=live, today=today, requests=requests, before=before, connect=connect, sent=sent)


def _ask(side: OrderSide, name: str = "x") -> OrderRequest:
    return OrderRequest(
        instrument=ALPHA, side=side, quantity=Decimal(1), order_type=OrderType.MARKET, client_order_id=name
    )


@pytest.mark.parametrize("level", PermitLevel)
def test_the_level_of_the_permit_reaches_every_order(ordering, level: PermitLevel) -> None:
    """허가의 단계가 실전 구현에 닿는다: read는 하나도, sell은 매수만 못 보낸다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    ordering.live.permit(level)
    broker = ordering.connect()
    actions = {
        "0012U": lambda: broker.place_order(_ask(OrderSide.BUY, "b")),
        "0011U": lambda: broker.place_order(_ask(OrderSide.SELL, "s")),
        "0013U": lambda: broker.cancel_order("0001569157"),
    }
    allowed = {"read": [], "sell": ["0011U", "0013U"]}.get(level.value, list(actions))
    for code, action in actions.items():
        if code in allowed:
            action()
        else:
            with pytest.raises(LiveOrderRefusedError):
                action()
    assert ordering.sent() == allowed


@pytest.mark.parametrize("level", [PermitLevel.ASK, PermitLevel.RUN, PermitLevel.SELL])
def test_a_locked_account_opens_for_reading_only(ordering, level: PermitLevel) -> None:
    """스스로 잠긴 동안에는 허가가 있어도 연결이 주문과 취소를 보내지 않고 조회는 한다. 회차가 건 표만 그 연결의 주문을 막지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    ordering.live.permit(level)
    access = LiveAccess(ordering.live.paths, ordering.live.env, lambda: ordering.today.now)
    broker = open_broker(ordering.live.paths, MarketView(last_day=date(2026, 12, 23)), ordering.live.env, access)
    stop = access.inputs().stop
    assert LiveGuard.from_env(ordering.live.paths, access.inputs(), ordering.live.env).stop is stop
    LiveStop(ordering.live.paths).lock("x", "place_failed", "까닭", ordering.today.now)
    for action in (lambda: broker.place_order(_ask(OrderSide.SELL)), lambda: broker.cancel_order("0001569157")):
        with pytest.raises(LiveOrderRefusedError):
            action()
    assert ordering.sent() == [] and broker.get_day_orders(date(2026, 12, 24)) is not None
    stop.clear("고쳤다", ordering.today.now)
    stop.arm("2026-12-24-daily", ordering.today.now, is_ordering=True)
    broker.place_order(_ask(OrderSide.SELL, "s"))
    assert ordering.sent() == ["0011U"]


def _revoke(world: SimpleNamespace) -> None:
    (world.live.folders["permit"] / "live-permit.json").unlink()


def _expire(world: SimpleNamespace) -> None:
    world.today.now = datetime(2027, 1, 20, 15, 0, tzinfo=UTC)  # 서울은 끝 날의 다음 날 0시


def _starts_tomorrow(world: SimpleNamespace) -> None:
    file = world.live.folders["permit"] / "live-permit.json"
    text = file.read_text(encoding="utf-8")
    assert json.loads(text)["from"] == "2026-12-23"
    file.write_text(text.replace('"2026-12-23"', '"2026-12-25"'), encoding="utf-8")
    now = world.today.now
    assert read_permit(world.live.folders["permit"], now=now).permit.first == date(2026, 12, 25)  # 읽히는 허가다


def _permit_of_another(world: SimpleNamespace) -> None:
    world.live.permit(PermitLevel.RUN, "11112222")


def _account_of_another(world: SimpleNamespace) -> None:
    world.live.paths.account_file.unlink()
    record_account(world.live.paths.account_file, account_check("11112222", world.live.key))


def _all_of_another(world: SimpleNamespace) -> None:
    # 허가와 account.json이 서로 맞아도 연결을 만든 키의 것이 아니다.
    _permit_of_another(world)
    _account_of_another(world)


def _no_account(world: SimpleNamespace) -> None:
    world.live.paths.account_file.unlink()


def _broken_account(world: SimpleNamespace) -> None:
    world.live.paths.account_file.write_text("{", encoding="utf-8")


def _only_read(world: SimpleNamespace) -> None:
    world.live.permit(PermitLevel.READ)


CHANGES = [
    _revoke, _expire, _starts_tomorrow, _permit_of_another, _account_of_another, _all_of_another, _no_account, _broken_account, _only_read,
]  # fmt: skip


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_after_the_connection_stops_the_next_order(ordering, change: Callable[[SimpleNamespace], None]) -> None:
    """연결을 만든 뒤 허가나 짝이 바뀌면 다음 주문과 취소가 나가지 않는다. 되돌리면 다시 나간다(답을 기억하지 않음).

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    live, start = ordering.live, ordering.today.now
    live.permit(PermitLevel.RUN)
    broker = ordering.connect()
    broker.place_order(_ask(OrderSide.BUY, "first"))
    count = len(ordering.requests)

    change(ordering)
    for action in (
        lambda: broker.place_order(_ask(OrderSide.BUY, "second")),
        lambda: broker.place_order(_ask(OrderSide.SELL, "second")),
        lambda: broker.cancel_order("0001569157"),
    ):
        with pytest.raises(LiveOrderRefusedError) as refused:
            action()
        assert "11112222" not in str(refused.value) and "98765432" not in str(refused.value)
    assert len(ordering.requests) == count

    ordering.today.now = start
    live.permit(PermitLevel.RUN)
    live.paths.account_file.unlink(missing_ok=True)
    record_account(live.paths.account_file, account_check(NUMBER, live.key))
    broker.place_order(_ask(OrderSide.BUY, "second"))
    assert ordering.sent() == ["0012U", "0012U"]


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_while_the_token_is_made_stops_that_order(ordering, change: Callable[[SimpleNamespace], None]) -> None:
    """첫 검사를 지난 뒤 토큰을 받는 사이에 바뀌어도 그 주문은 나가지 않고, 기록에도 남지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    ordering.live.permit(PermitLevel.RUN)
    broker = ordering.connect()
    ordering.before.append(lambda: change(ordering))
    with pytest.raises(LiveOrderRefusedError):
        broker.place_order(_ask(OrderSide.BUY))
    assert len(ordering.requests) == 1 and ordering.sent() == []
    assert not ordering.live.paths.live_orders_file.exists()


def test_the_last_day_of_the_permit_still_orders(ordering) -> None:
    """날은 서울의 날이고 끝 날까지 된다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    ordering.live.permit(PermitLevel.RUN)
    ordering.today.now = datetime(2027, 1, 20, 14, 59, tzinfo=UTC)
    ordering.connect().place_order(_ask(OrderSide.BUY))
    assert ordering.sent() == ["0012U"]


def test_a_permit_from_tomorrow_starts_at_midnight_in_seoul(ordering) -> None:
    """첫 날이 내일이면 오늘은 단계가 없고, 서울의 그날 0시부터 된다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    ordering.live.permit(PermitLevel.RUN)
    access = LiveAccess(ordering.live.paths, ordering.live.env, lambda: ordering.today.now)
    access.open_with(account_check(NUMBER, ordering.live.key))
    _starts_tomorrow(ordering)
    levels = []
    for now in (datetime(2026, 12, 24, 14, 59, tzinfo=UTC), datetime(2026, 12, 24, 15, 0, tzinfo=UTC)):
        ordering.today.now = now
        levels.append(access.order_level())
    assert levels == [None, PermitLevel.RUN]


def test_orders_are_recorded_in_the_file_of_the_live_account(ordering) -> None:
    """주문 기록은 모의와 다른 이름의 파일이고, 새로 만든 연결도 읽어 같은 주문을 두 번 보내지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    paths = ordering.live.paths
    ordering.live.permit(PermitLevel.RUN)
    ordering.connect().place_order(_ask(OrderSide.BUY))
    with pytest.raises(DuplicateOrderError):
        ordering.connect().place_order(_ask(OrderSide.BUY))
    assert ordering.sent() == ["0012U"]
    assert paths.live_orders_file.exists() and not paths.broker_orders_file.exists()
    assert paths.live_orders_file.name != paths.broker_orders_file.name


def test_nothing_orders_while_adopting_or_before_the_connection(ordering) -> None:
    """받아들이기의 연결은 허가가 있어도 주문하지 못한다. 키를 보기 앞에는 단계가 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    ordering.live.permit(PermitLevel.RUN)
    with pytest.raises(LiveOrderRefusedError):
        ordering.connect(is_adopting=True).place_order(_ask(OrderSide.BUY))
    assert LiveAccess(ordering.live.paths, ordering.live.env, lambda: ordering.today.now).order_level() is None
    assert ordering.requests == []


def test_the_constant_alone_stops_a_permitted_order(ordering, monkeypatch: pytest.MonkeyPatch) -> None:
    """모든 것이 맞아도 상수가 거짓이면 요청이 0건이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(CONSTANT, LIVE_ORDERS_RELEASED)
    ordering.live.permit(PermitLevel.RUN)
    broker = ordering.connect()
    for action in (
        lambda: broker.place_order(_ask(OrderSide.BUY)),
        lambda: broker.place_order(_ask(OrderSide.SELL)),
        lambda: broker.cancel_order("0001569157"),
    ):
        with pytest.raises(LiveOrderRefusedError, match="not released"):
            action()
    assert ordering.requests == [] and not ordering.live.paths.live_orders_file.exists()


# ---- 실전의 자동 투자 켜기 ---------------------------------------------------------------


@pytest.fixture
def switch(live, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """받아들인 실전 계좌, read 허가, 꺼진 스위치, 끝 네 자리를 치는 사람.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    assert live.go("adopt") == 0
    live.paths.auto_trading_file.unlink()
    person = SimpleNamespace(answer="5432", asked=[], meanwhile=lambda: None)

    def ask(question: str) -> str:
        person.asked.append(question)
        person.meanwhile()
        return person.answer

    monkeypatch.setattr("roboframework.trading.terminal.is_terminal", lambda: True)
    monkeypatch.setattr("roboframework.trading.terminal.ask", ask)
    return SimpleNamespace(live=live, person=person, file=live.paths.auto_trading_file, on=lambda *more: live.go("auto", "on", *more))


@pytest.mark.parametrize("level", PermitLevel)
def test_a_person_turns_the_live_switch_on(switch, level: PermitLevel, capsys) -> None:
    """어느 단계의 허가로도 켜지고 뜻을 말한다. 스위치 말고는 바꾸지 않고, 두 번 치면 그대로다. 끄기는 묻지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    live = switch.live
    live.permit(level)
    permit, journal = (live.folders["permit"] / "live-permit.json").read_bytes(), live.journal()
    capsys.readouterr()
    assert switch.on("--reason", "시험 회차") == 0
    shown = "".join(capsys.readouterr())
    assert f"허가가 {level.value}" in shown and "켰다" in shown and "98765432" not in shown
    assert ("주문할 수 있는 허가가 없다" in shown) is (level is PermitLevel.READ)
    first = switch.file.read_bytes()
    saved = json.loads(first)
    assert (saved["enabled"], saved["changed_by"], saved["reason"]) == (True, "command", "시험 회차")
    assert switch.file.stat().st_mode & 0o777 == 0o600
    assert switch.on() == 0 and "이미 켜져 있다" in capsys.readouterr().out and switch.file.read_bytes() == first
    assert (live.folders["permit"] / "live-permit.json").read_bytes() == permit and live.journal() == journal
    assert not live.paths.live_stop_file.exists()
    asked = len(switch.person.asked)
    assert live.go("auto", "off") == 0 and len(switch.person.asked) == asked
    assert json.loads(switch.file.read_text(encoding="utf-8"))["enabled"] is False


def _no_permit(live) -> None:
    (live.folders["permit"] / "live-permit.json").unlink()


def _late(live) -> None:
    live.go = lambda *command: live.run(*command, now=datetime(2027, 1, 21, tzinfo=UTC), own_broker=False, inputs=False)


def _locked(live) -> None:
    LiveStop(live.paths).lock("2026-12-23-daily", "place_failed", "지어낸 까닭", MADE)


def _paper_journal(live) -> None:
    live.paths.journal_file.write_bytes(live.journal().replace(b'"live"', b'"paper"'))


TROUBLES: dict[str, Callable] = {
    "no permit": _no_permit,
    "broken permit": lambda live: (live.folders["permit"] / "live-permit.json").write_text("{", encoding="utf-8"),
    "late": _late,
    "permit of another account": lambda live: live.permit(number="12345678-01"),
    "keys of another account": lambda live: live.keys("12345678-01"),
    "no keys": lambda live: Path(live.env["ROBOFRAMEWORK_SECRETS_FILE"]).unlink(),
    "no account.json": lambda live: live.paths.account_file.unlink(),
    "broken account.json": lambda live: live.paths.account_file.write_text("{}", encoding="utf-8"),
    "locked": _locked,
    "unfinished": lambda live: LiveStop(live.paths).arm("2026-12-23-daily", MADE),
    "unfinished in the journal": lambda live: OrderJournal(live.paths.folder).append(
        "run_started", at=MADE, run="2026-12-23-daily", day="2026-12-23"
    ),
    "unreadable lock": lambda live: live.paths.live_stop_file.write_text("{", encoding="utf-8"),
    "not adopted": lambda live: live.paths.journal_file.unlink(),
    "broken journal": lambda live: live.paths.journal_file.write_bytes(live.journal() + b"{"),
    "paper journal": _paper_journal,
}


@pytest.mark.parametrize("when", ["before", "while asked"])
@pytest.mark.parametrize("name", list(TROUBLES))
def test_the_live_switch_stays_off_when_anything_is_unknown(switch, name: str, when: str, capsys) -> None:
    """조건이 하나라도 어긋나면 묻지도 켜지도 않는다. 사람이 답하는 사이에 어긋나도 켜지 않는다. 끄기는 뚜렷한 모의의 폴더 말고는 된다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    live = switch.live
    if when == "before":
        TROUBLES[name](live)
    elif name == "late":
        switch.person.meanwhile = lambda: setattr(live.clock, "now", datetime(2027, 1, 21, tzinfo=UTC))
    else:
        switch.person.meanwhile = lambda: TROUBLES[name](live)
    capsys.readouterr()
    assert switch.on() == 1
    shown = "".join(capsys.readouterr())
    assert "멈춤:" in shown and "켰다" not in shown and "98765432" not in shown and "12345678" not in shown
    assert not switch.file.exists() and len(switch.person.asked) == (when == "while asked")
    assert live.go("auto", "off") == (1 if name == "paper journal" else 0)


@pytest.mark.parametrize("why", ["terminal", "number", "level", "busy", "reason", "unwritable", "lock file"])
def test_the_live_switch_needs_a_person(switch, why: str, monkeypatch, capsys) -> None:
    """터미널이 아님, 틀린 끝 네 자리, 답하는 사이에 바뀐 허가, 도는 회차, 틀린 까닭, 쓸 수 없는 폴더면 켜지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    live, lock, more = switch.live, OrderJournal(switch.live.paths.folder).lock(), ()
    if why == "terminal":
        monkeypatch.setattr("roboframework.trading.terminal.is_terminal", lambda: False)
        with pytest.raises(AutoSwitchError):  # 함수를 바로 불러도 같다
            turn_on_live_switch(live.paths, reason=None, at=MADE)
    elif why == "number":
        switch.person.answer = "8765"
    elif why == "level":
        switch.person.meanwhile = lambda: live.permit(PermitLevel.RUN)
    elif why == "reason":
        more = ("--reason", "가" * 201)
    elif why == "lock file":
        live.paths.lock_file.unlink()
        live.paths.lock_file.mkdir()
    elif why == "unwritable":

        def fail(*_: object) -> None:
            raise PermissionError(13, "x", str(live.paths.folder))

        monkeypatch.setattr("roboframework.trading.auto_switch.write_private_file", fail)
    else:
        lock.__enter__()
    capsys.readouterr()
    assert switch.on(*more) == (2 if why == "reason" else 1)
    if why == "busy":
        lock.__exit__(None, None, None)
    if why != "busy":
        assert str(live.paths.folder) not in "".join(capsys.readouterr())
    assert not switch.file.exists() and len(switch.person.asked) == (why not in ("terminal", "reason"))


def test_a_live_switch_that_is_on_places_no_order(switch, ordering, monkeypatch) -> None:
    """켜도 read 허가는 시험 회차까지고, run 허가여도 상수가 거짓이면 증권사로 나가는 주문 요청이 0건이다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    live = switch.live
    monkeypatch.setattr(CONSTANT, LIVE_ORDERS_RELEASED)
    assert live.run("run", "--targets", live.day, "--dry-run") == 4  # 꺼져 있으면 시험 회차도 하지 않는다
    assert switch.on() == 0
    assert live.run("run", "--targets", live.day, "--dry-run") == 0
    live.live.permit = replace(live.live.permit, level=PermitLevel.READ)
    assert live.run("run", "--targets", live.day) == 1 and live.last()["status"] == "live_refused"
    assert live.broker.placed == [] and ordering.sent() == []
    live.permit(PermitLevel.RUN)
    live.live.permit = replace(live.live.permit, level=PermitLevel.RUN)
    refused: list[str] = []

    def place(request: OrderRequest) -> None:
        try:
            ordering.connect().place_order(request)
        except LiveOrderRefusedError as error:
            refused.append(str(error))
            raise

    live.broker.on_place = place
    assert live.run("run", "--targets", live.day) == 1 and live.last()["status"] == "place_failed"
    assert len(refused) == 1 and "not released" in refused[0] and ordering.sent() == []


def test_only_a_live_run_records_its_release(live, make_world, targets) -> None:
    """회차 첫 줄에 실전은 주문 코드의 번호를, 모의는 읽은 목표 파일의 지문을 남긴다.

    @doc: knowledge/semantic/design/EngineTrading.md#33-기록-종류
    """

    def first(world) -> dict[str, object]:
        lines = [json.loads(text) for text in world.journal().decode().splitlines()]
        return next(line for line in lines if line["type"] == "run_started")

    assert live.go("adopt") == 0
    live.permit(PermitLevel.RUN)
    live.live.permit = replace(live.live.permit, level=PermitLevel.RUN)
    assert live.run("run", "--targets", live.day) == 0
    assert first(live)["release"] == LIVE_RELEASE
    paper = make_world("paper")
    paper.begin()
    paper_target = targets()
    assert paper.run("run", "--targets", paper_target) == 0
    paper_start = first(paper)
    assert set(paper_start) == {"type", "at", "run", "day", "target_sha256"}
    assert paper_start["target_sha256"] == hashlib.sha256(Path(paper_target).read_bytes()).hexdigest()


@pytest.mark.parametrize("by", CHANGED_BY)
def test_the_shared_switch_function_always_refuses_live(switch, by: str, tmp_path: Path) -> None:
    """허가와 터미널이 모두 있어도 API, 텔레그램, 서비스가 부르는 함수는 실전을 켜지 않는다. 계좌를 모의로 잘못 넘겨도 같다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    for account in AccountMode:
        with pytest.raises(AutoSwitchError) as caught:
            set_auto_switch(switch.live.paths, enabled=True, by=by, reason=None, at=MADE, account=account)
        assert caught.value.code == "live_account"
    # 받아들인 줄이 없어도 account.json이 있으면 실전의 폴더다. 둘 다 없는 폴더라도 실전으로 켜라는 말은 듣지 않는다.
    switch.live.paths.journal_file.unlink()
    for is_link in (False, True):
        if is_link:  # 끊긴 링크여도 없는 것으로 보지 않는다
            switch.live.paths.account_file.unlink()
            switch.live.paths.account_file.symlink_to(tmp_path / "gone")
        for account in AccountMode:
            with pytest.raises(AutoSwitchError, match="live account"):
                set_auto_switch(switch.live.paths, enabled=True, by=by, reason=None, at=MADE, account=account)
    empty = AccountPaths(tmp_path / "empty")
    with pytest.raises(AutoSwitchError, match="live account"):
        set_auto_switch(empty, enabled=True, by=by, reason=None, at=MADE, account=AccountMode.LIVE)
    assert not switch.file.exists() and not empty.folder.exists()
    assert set_auto_switch(empty, enabled=True, by=by, reason=None, at=MADE).enabled  # 모의는 앞과 같다


@pytest.mark.parametrize("left", ["on", "broken", "off", "none"])
def test_the_first_adoption_turns_a_left_switch_off(live, left: str, capsys) -> None:
    """앞서 남은 스위치가 켜져 있거나 읽을 수 없으면 첫 받아들이기가 끄고 말한다. 그 뒤의 받아들이기는 건드리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    file, live.live.is_switched_on = live.paths.auto_trading_file, False
    if left == "broken":
        file.write_text("{", encoding="utf-8")
    elif left == "off":
        file.write_text(json.dumps(json.loads(file.read_text(encoding="utf-8")) | {"enabled": False}), encoding="utf-8")
    elif left == "none":
        file.unlink()
    before = file.read_bytes() if file.exists() else None
    assert live.go("adopt") == 0
    shown = capsys.readouterr().out
    if left in ("on", "broken"):
        saved = json.loads(file.read_text(encoding="utf-8"))
        assert (saved["enabled"], saved["changed_by"]) == (False, "command") and "첫 adopt" in saved["reason"]
        assert "스위치를 껐다" in shown and ("켜져 있던" in shown) is (left == "on")
    else:
        assert "스위치를 껐다" not in shown and (file.read_bytes() if file.exists() else None) == before
    live.live.is_switched_on = True
    file.write_text(json.dumps({"enabled": True, "changed_at": MADE.isoformat(), "changed_by": "command", "reason": None}), encoding="utf-8")
    kept = file.read_bytes()
    live.live.is_switched_on = False
    assert live.go("adopt") == 0 and file.read_bytes() == kept


def test_a_left_switch_that_cannot_be_turned_off_stops_the_adoption(live, monkeypatch, capsys) -> None:
    """끄지 못하면 증권사를 부르지도, 받아들이지도 않는다. 받아들이는 사이에 켜졌으면 다시 끄고, 그때 끄지 못하면 1로 끝난다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    live.live.is_switched_on = False

    def fail(*_: object) -> None:
        raise PermissionError(13, "x")

    with monkeypatch.context() as patch:
        patch.setattr("roboframework.trading.auto_switch.write_private_file", fail)
        assert live.go("adopt") == 1 and "끄지 못했다" in capsys.readouterr().err
    assert not live.journal() and not live.paths.account_file.exists()
    answers = iter([True, False])
    monkeypatch.setattr("roboframework.trading.cli._turn_off_left_switch", lambda *_: next(answers))
    assert live.go("adopt") == 1 and live.journal()


def test_only_the_command_can_turn_the_live_switch_on() -> None:
    """실전을 켜는 함수의 이름은 명령의 두 모듈과 스위치 모듈에만 있다. API, 텔레그램, 에이전트, 서비스는 늘 거절하는 함수만 쓴다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    package = SOURCES / "roboframework"
    found = {
        name: {str(path.relative_to(package)) for path in package.rglob("*.py") if name in path.read_text(encoding="utf-8")}
        for name in ("turn_on_live_switch", "live_commands.turn_on", "auto_trading_file")
    }
    assert found == {
        "turn_on_live_switch": {"trading/auto_switch.py", "trading/live_commands.py"},
        "live_commands.turn_on": {"trading/cli.py"},
        "auto_trading_file": {"trading/accounts.py", "trading/auto_switch.py"},
    }


# ---- 소스 훑기 ---------------------------------------------------------------------------


def _is_false(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _reaches_live(text: str) -> list[str]:
    """실전 모듈의 이름을 적은 곳과, allow_live를 켤 수 있는 곳. 받은 값을 그대로 넘기는 allow_live=allow_live는 뺀다."""
    found = []
    tree = ast.parse(text)
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef) and node.body and isinstance(node.body[0], ast.Expr)
    }
    # 값이 없거나 거짓인 칸의 선언(allow_live: bool = False)은 켜는 것이 아니다.
    off = {
        id(node.target)
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign) and (node.value is None or _is_false(node.value))
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [getattr(node, "module", None) or "", *(alias.name for alias in node.names)]
            if any("kis_live" in name or "KisLiveBroker" in name for name in names):
                found.append("import")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            if "kis_live" in node.value or "KisLiveBroker" in node.value or node.value in ("allow_live", "_allow_live"):
                found.append("text")
        elif isinstance(node, ast.keyword) and node.arg == "allow_live":
            is_passing = isinstance(node.value, ast.Name) and node.value.id == "allow_live"
            if not is_passing and not _is_false(node.value):
                found.append("allow")
        elif isinstance(node, ast.Attribute) and node.attr == "_allow_live" and isinstance(node.ctx, ast.Store):
            found.append("set")
        elif isinstance(node, ast.Name) and node.id == "allow_live" and isinstance(node.ctx, ast.Store) and id(node) not in off:
            found.append("assign")
        elif isinstance(node, ast.arguments):
            places = [*node.posonlyargs, *node.args]
            given = [*zip(places[len(places) - len(node.defaults) :], node.defaults, strict=True)]
            given += [(item, value) for item, value in zip(node.kwonlyargs, node.kw_defaults, strict=True) if value is not None]
            found += ["default" for item, value in given if item.arg == "allow_live" and not _is_false(value)]
    return found


def test_only_one_place_reaches_the_live_broker() -> None:
    """실전 모듈을 가져오거나 allow_live를 참으로 주는 곳은 open_broker 하나다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    for text, kinds in (
        ("from roboframework.broker import kis_live", ["import"]),
        ("import roboframework.broker.kis_live as x", ["import"]),
        ("import importlib\nimportlib.import_module('roboframework.broker.kis_live')", ["text"]),
        ("make(allow_live=True)", ["allow"]),
        ("make(allow_live=is_on)", ["allow"]),
        ("make(**{'allow_live': True})", ["text"]),
        ("broker._allow_live = True", ["set"]),
        ("setattr(broker, '_allow_live', True)", ["text"]),
        ("allow_live = True\nmake(allow_live=allow_live)", ["assign"]),
        ("allow_live, other = True, 1", ["assign"]),
        ("(allow_live := True)", ["assign"]),
        ("class Setting:\n    allow_live: bool = True", ["assign"]),
        ("class Setting:\n    allow_live: bool = False", []),
        ("class Setting:\n    allow_live: bool", []),
        ("def f(allow_live=True):\n    make(allow_live=allow_live)", ["default"]),
        ("def f(other, /, allow_live: bool = is_on, more=False):\n    pass", ["default"]),
        ("async def f(*, other, allow_live=True):\n    pass", ["default"]),
        ("f = lambda allow_live=True: make(allow_live=allow_live)", ["default"]),
        ("def f(allow_live, other=True, *, more=True):\n    make(allow_live=allow_live)", []),
        ("def make(allow_live=False):\n    '''allow_live'''\n    return super().make(allow_live=allow_live)", []),
    ):
        assert _reaches_live(text) == kinds, text
    found = {
        path.relative_to(SOURCES).as_posix(): set(kinds)
        for path in sorted(SOURCES.rglob("*.py"))
        if (kinds := _reaches_live(path.read_text(encoding="utf-8")))
    }
    allowed = {
        "roboframework/broker/client.py": {"set", "text"},  # 받는 곳: 생성자와 속성
        "roboframework/broker/kis_live.py": {"text"},  # 자기 이름(repr)
        "roboframework/trading/open_broker.py": {"allow", "import"},
    }
    assert found == allowed


def test_orders_are_not_released() -> None:
    """결정 나 앞에는 상수가 거짓이다. 키의 이름은 세 모듈이 같다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    from roboframework.broker import kis_live
    from roboframework.services import secret_split

    assert LIVE_ORDERS_RELEASED is False and LIVE_RELEASE == 1
    assert LIVE_ORDER_NAMES == secret_split.LIVE_ORDER_NAMES
    assert LIVE_ORDER_NAMES == (kis_live.APP_KEY_NAME, kis_live.APP_SECRET_NAME, kis_live.ACCOUNT_NAME)
