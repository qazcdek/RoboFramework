"""투자 이력 올리기의 단위 테스트. Supabase는 메모리 안의 가짜 PostgREST이고 외부 API를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#97-투자-이력-올리기
"""

import json
import logging
import urllib.parse
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from zoneinfo import ZoneInfo

from roboframework.allocation import ZeroCostModel
from roboframework.broker import OrderFillSummary
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.models import TargetWeights
from roboframework.risk import RiskGate
from roboframework.trading import OrderJournal, OrderRunner, RunStatus
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import read_auto_switch, set_auto_switch
from roboframework.trading.fills import record_fills
from roboframework.trading.cli import main
from roboframework.trading.history import (
    PostgrestClient,
    SyncError,
    mask_long_numbers,
    sync_history,
)
from roboframework.trading.results import result_record, write_result

SEOUL = ZoneInfo("Asia/Seoul")
URL = "https://example.supabase.co"
KEY = "sb_publishable_testkey123"
TOKEN = "header.payload-token-xyz.signature"
DAY1 = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
DAY2 = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
PRICES = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
UNIQUE = {
    "trading_accounts": ("alias",),
    "trading_runs": ("account_id", "run_id"),
    "trading_orders": ("account_id", "client_order_id"),
    "account_valuations": ("account_id", "day"),
    "trading_fills": ("account_id", "day", "broker_order_id", "filled_quantity"),
}


class FakeRest:
    """메모리 안의 PostgREST. 겹치는 행은 409(23505), 읽기는 limit·offset으로 나눈다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def __init__(self, *, vary_unordered_pages: bool = False) -> None:
        self.tables: dict[str, list[dict]] = {name: [] for name in UNIQUE}
        self.requests: list[HttpRequest] = []
        self.fail: object = None
        self.before_post = None
        self.page = 1000
        self.vary_unordered_pages = vary_unordered_pages
        self.old_fills = False
        # trading_runs.status의 SQL 제약. None이면 검사하지 않는다.
        self.run_statuses: set[str] | None = None

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        parts = urllib.parse.urlsplit(request.url)
        assert parts.path.startswith("/rest/v1/")
        assert request.headers["apikey"] == KEY
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if callable(self.fail):
            answer = self.fail(request)
            if answer is not None:
                return answer
        table = parts.path.removeprefix("/rest/v1/")
        query = dict(urllib.parse.parse_qsl(parts.query))
        if table == "trading_fills" and self.old_fills:
            # 두 번째 마이그레이션 전의 표: 새 열이 없다.
            body = {"code": "42703", "message": "column trading_fills.day does not exist"}
            return HttpResponse(status=400, body=json.dumps(body).encode())
        if request.method == "GET":
            return self._get(table, query)
        assert request.headers["prefer"] == "return=representation"
        if self.before_post is not None and self.before_post(table):
            self.before_post = None
        return self._post(table, json.loads(request.body))

    def _get(self, table: str, query: dict) -> HttpResponse:
        limit, offset = int(query.pop("limit")), int(query.pop("offset"))
        assert limit == 1000
        columns = query.pop("select").split(",")
        order = query.pop("order", None)
        rows = [
            row for row in self.tables[table]
            if all(str(row.get(name)) == value.removeprefix("eq.") for name, value in query.items())
        ]
        if order is not None:
            assert order == "id.asc"
            rows.sort(key=lambda row: row["id"])
        elif self.vary_unordered_pages and offset % 2:
            rows.reverse()
        page = rows[offset : offset + min(limit, self.page)]
        return _ok([{c: row.get(c) for c in columns} for row in page])

    def _post(self, table: str, rows: list[dict]) -> HttpResponse:
        if table == "trading_runs" and self.run_statuses is not None:
            if any(row["status"] not in self.run_statuses for row in rows):
                # 한 행이라도 제약을 어기면 묶음 전체가 거절된다.
                body = {"code": "23514", "message": 'new row violates check constraint "trading_runs_status_check"'}
                return HttpResponse(status=400, body=json.dumps(body).encode())
        added = []
        for row in rows:
            assert "user_id" not in row
            if self._exists(table, row):
                return HttpResponse(status=409, body=json.dumps({"code": "23505", "message": "duplicate key"}).encode())
            added.append({"id": str(uuid.uuid4()), **row})
        if table == "trading_orders":
            run_ids = {row["id"] for row in self.tables["trading_runs"]}
            assert all(row["run_id"] in run_ids for row in added)
        if table == "trading_fills":
            order_ids = {row["id"] for row in self.tables["trading_orders"]}
            assert all(row["order_id"] in order_ids for row in added)
        self.tables[table].extend(added)
        return HttpResponse(status=201, body=json.dumps(added).encode())

    def _exists(self, table: str, row: dict) -> bool:
        key = UNIQUE[table]
        return any(all(old.get(k) == row.get(k) for k in key) for old in self.tables[table])


def _ok(rows: list) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps(rows).encode())


@pytest.fixture
def account(tmp_path: Path, broker_class):
    """받아들인 모의 계좌 폴더(BETA 100주, 현금 900만 원)와 회차를 돌리는 함수.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    paths = AccountPaths(tmp_path / "account")
    risk = tmp_path / "risk.toml"
    risk.write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    broker = broker_class(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
    now = {"at": DAY1}

    def runner() -> OrderRunner:
        return OrderRunner(
            broker=broker,
            gate=RiskGate(risk),
            journal=OrderJournal(paths.folder),
            cost_model=ZeroCostModel(),
            clock=lambda: now["at"],
            auto_switch=lambda: read_auto_switch(paths),
        )

    runner().adopt(prices=PRICES)

    def run(at: datetime, *, message: str | None = None, weight: str = "0.3"):
        now["at"] = at
        target = TargetWeights(
            as_of=at, weights={ALPHA: Decimal(weight)}, cash={Currency.KRW: 1 - Decimal(weight)}
        )
        result = runner().run_once(target=target, prices=PRICES)
        record = result_record(result, at=at, exit_code=0)
        if message is not None:
            record["message"] = message
        write_result(paths, record)
        broker.fill_all()
        return result

    return {"paths": paths, "broker": broker, "run": run, "now": now}


def _client(rest: FakeRest) -> PostgrestClient:
    return PostgrestClient(url=URL, publishable_key=KEY, access_token=lambda: TOKEN, http=rest)


def _session(paths: AccountPaths, user_id: str = "user-1") -> None:
    paths.folder.mkdir(parents=True, exist_ok=True)
    paths.supabase_session_file.write_text(
        json.dumps({
            "access_token": TOKEN,
            "refresh_token": "refresh-abc",
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "user": {"id": user_id, "email": "a@example.com", "email_confirmed_at": None, "created_at": None},
        }),
        encoding="utf-8",
    )


def test_upload_maps_columns(account) -> None:
    """표마다 올린 행의 열: 별칭과 모드만인 계좌, 회차, 주문, 평가.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1, message="order 0000117057 for account 50123456-01 failed")
    rest = FakeRest()

    summary = sync_history(account["paths"], alias="paper main", client=_client(rest))

    [acc] = rest.tables["trading_accounts"]
    assert {k: v for k, v in acc.items() if k != "id"} == {"broker": "kis", "mode": "paper", "alias": "paper main"}
    [run] = rest.tables["trading_runs"]
    assert run["account_id"] == acc["id"] and run["run_id"] == "2026-12-24-daily"
    assert run["day"] == "2026-12-24" and run["status"] == "done" and run["approval"] == "not_required"
    assert run["dry_run"] is False and run["placed_count"] == 2
    assert run["message"] == "order *** for account ***-01 failed"
    assert run["started_at"] and run["finished_at"]
    orders = rest.tables["trading_orders"]
    assert [(o["side"], o["symbol"], o["quantity"]) for o in orders] == [("sell", "000002", "100"), ("buy", "000001", "300")]
    assert all(o["run_id"] == run["id"] and o["account_id"] == acc["id"] for o in orders)
    assert orders[0]["broker_order_id"] == "B1" and orders[0]["submitted_status"] == "pending"
    assert orders[0]["order_type"] == "market" and orders[0]["limit_price"] is None
    assert orders[0]["order_value"] == "1000000" and orders[0]["asset_class"] == "stock"
    [value] = rest.tables["account_valuations"]
    assert value["day"] == "2026-12-24" and value["cash"] == "9000000" and value["holdings_value"] == "1000000"
    assert summary.added == {"trading_accounts": 1, "trading_runs": 1, "trading_orders": 2, "account_valuations": 1,
                             "trading_fills": 0}
    assert summary.skipped == () and summary.unvalued == ()


def test_second_sync_adds_nothing_and_continues(account) -> None:
    """두 번 돌려도 중복이 없고, 새 회차만 더한다. 1,000행보다 많은 표도 나눠 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
    """
    account["run"](DAY1)
    rest = FakeRest()
    sync_history(account["paths"], alias="paper", client=_client(rest))
    counts = {name: len(rows) for name, rows in rest.tables.items()}

    again = sync_history(account["paths"], alias="paper", client=_client(rest))

    assert {name: len(rows) for name, rows in rest.tables.items()} == counts
    assert set(again.added.values()) == {0}
    assert again.existing == {"trading_accounts": 1, "trading_runs": 1, "trading_orders": 2, "account_valuations": 1,
                              "trading_fills": 0}
    account["run"](DAY2, weight="0.4")
    rest.page = 1
    later = sync_history(account["paths"], alias="paper", client=_client(rest))
    assert later.added["trading_runs"] == 1 and later.added["account_valuations"] == 1
    assert [r["run_id"] for r in rest.tables["trading_runs"]] == ["2026-12-24-daily", "2026-12-25-daily"]


def test_second_sync_reads_existing_orders_in_the_same_order_on_every_page(account) -> None:
    """정렬 없는 조회에서 스캔 순서가 바뀌어도 기존 주문을 놓치거나 다시 올리지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
    """
    account["run"](DAY1)
    rest = FakeRest(vary_unordered_pages=True)
    rest.page = 1
    sync_history(account["paths"], alias="paper", client=_client(rest))
    rest.requests.clear()

    result = sync_history(account["paths"], alias="paper", client=_client(rest))

    assert result.existing["trading_orders"] == 2 and result.added["trading_orders"] == 0
    assert all(request.method == "GET" for request in rest.requests)


def test_unfinished_run_and_failed_order(account, broker_class) -> None:
    """끝나지 않은 회차는 올리지 않고, 증권사가 받지 않은 주문은 증권사 번호와 상태가 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#971-읽는-곳
    """
    account["broker"].fail_place_at = 2
    account["run"](DAY1)
    journal = OrderJournal(account["paths"].folder)
    journal.append("run_started", at=DAY2, run="2026-12-25-daily", day="2026-12-25")
    rest = FakeRest()

    sync_history(account["paths"], alias="paper", client=_client(rest))

    assert [r["run_id"] for r in rest.tables["trading_runs"]] == ["2026-12-24-daily"]
    assert rest.tables["trading_runs"][0]["status"] == "place_failed"
    failed = rest.tables["trading_orders"][1]
    assert "broker_order_id" not in failed and "submitted_status" not in failed


@pytest.mark.parametrize(
    ("state", "approval"),
    [
        (None, "not_required"),
        ({"approval_needed": False, "approval": None}, "not_required"),
        ({"approval_needed": True, "approval": "approved"}, "approved"),
    ],
)
def test_approval_from_service_state(account, state, approval) -> None:
    """승인 여부는 매매 서비스의 그날 상태 파일에서 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    if state is not None:
        account["paths"].service_days_dir.mkdir(parents=True)
        (account["paths"].service_days_dir / "2026-12-24.json").write_text(json.dumps(state), encoding="utf-8")
    rest = FakeRest()

    sync_history(account["paths"], alias="paper", client=_client(rest))

    assert rest.tables["trading_runs"][0]["approval"] == approval


@pytest.mark.parametrize("content", ["{oops", json.dumps({"approval_needed": True, "approval": None})])
def test_broken_or_unanswered_state_skips_run(account, content) -> None:
    """상태 파일이 깨졌거나 승인이 필요했는데 답이 없으면 그 회차와 주문, 평가를 건너뛴다.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """
    account["run"](DAY1)
    account["paths"].service_days_dir.mkdir(parents=True)
    (account["paths"].service_days_dir / "2026-12-24.json").write_text(content, encoding="utf-8")
    rest = FakeRest()

    summary = sync_history(account["paths"], alias="paper", client=_client(rest))

    assert [run_id for run_id, _ in summary.skipped] == ["2026-12-24-daily"]
    assert rest.tables["trading_runs"] == [] and rest.tables["trading_orders"] == []
    assert rest.tables["account_valuations"] == []


def test_missing_after_snapshot_leaves_day_unvalued(account) -> None:
    """회차 뒤 계좌 조회가 없으면 그날 평가를 올리지 않는다. 결과 파일이 깨졌으면 메시지는 빈 글이다.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    folder = account["paths"].folder
    lines = (folder / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if '"phase": "after"' not in line]
    (folder / "journal.jsonl").write_text("\n".join(kept) + "\n", encoding="utf-8")
    (account["paths"].results_dir / "2026-12-24-daily.json").write_text("{oops", encoding="utf-8")
    rest = FakeRest()

    summary = sync_history(account["paths"], alias="paper", client=_client(rest))

    assert [str(day) for day in summary.unvalued] == ["2026-12-24"]
    assert rest.tables["account_valuations"] == []
    assert rest.tables["trading_runs"][0]["message"] == ""
    assert summary.warnings


def test_mask_and_alias_digits(account) -> None:
    """여섯 자리 이상 숫자는 가리고, 그런 숫자가 든 별칭은 보내기 전에 거부한다.

    @doc: knowledge/semantic/design/EngineTrading.md#974-가리기
    """
    assert mask_long_numbers("acct 12345678 at 20261224, 12345 ok") == "acct *** at ***, 12345 ok"
    rest = FakeRest()
    with pytest.raises(ValueError, match="six or more digits"):
        sync_history(account["paths"], alias="kis 123456", client=_client(rest))
    with pytest.raises(ValueError):
        sync_history(account["paths"], alias="", client=_client(rest))
    assert rest.requests == []


def test_live_or_unadopted_account_is_not_uploaded(tmp_path: Path, account) -> None:
    """실전 계좌와 받아들이지 않은 계좌는 아무것도 보내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#975-실전-계좌
    """
    rest = FakeRest()
    with pytest.raises(SyncError, match="not adopted"):
        sync_history(AccountPaths(tmp_path / "empty"), alias="paper", client=_client(rest))
    journal = OrderJournal(account["paths"].folder)
    adopted = journal.records()[0]
    adopted["snapshot"]["mode"] = "live"
    journal.append("adopted", at=DAY2, snapshot=adopted["snapshot"], baseline_equity="1", note="")
    with pytest.raises(SyncError, match="live"):
        sync_history(account["paths"], alias="paper", client=_client(rest))
    assert rest.requests == []


def test_same_alias_with_other_mode_stops(account) -> None:
    """같은 별칭의 계좌가 다른 모드이면 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
    """
    rest = FakeRest()
    rest.tables["trading_accounts"].append({"id": "acc-1", "alias": "paper", "mode": "live", "broker": "kis"})

    with pytest.raises(SyncError, match="live account"):
        sync_history(account["paths"], alias="paper", client=_client(rest))


def test_rows_added_meanwhile_are_skipped(account) -> None:
    """읽은 뒤 다른 프로세스가 같은 행을 넣어 409이면 다시 읽고 남은 것만 넣는다.

    @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
    """
    account["run"](DAY1)
    rest = FakeRest()

    def sneak(table: str) -> bool:
        if table == "trading_accounts":
            rest.tables[table].append({"id": "acc-1", "alias": "paper", "mode": "paper", "broker": "kis"})
            return True
        return False

    rest.before_post = sneak
    summary = sync_history(account["paths"], alias="paper", client=_client(rest))
    assert len(rest.tables["trading_accounts"]) == 1 and summary.added["trading_accounts"] == 0

    rest2 = FakeRest()
    first = {}

    def sneak_run(table: str) -> bool:
        if table == "trading_runs":
            first["row"] = {"id": "run-1", "account_id": rest2.tables["trading_accounts"][0]["id"],
                            "run_id": "2026-12-24-daily"}
            rest2.tables[table].append(first["row"])
            return True
        return False

    rest2.before_post = sneak_run
    summary = sync_history(account["paths"], alias="paper", client=_client(rest2))
    assert summary.added["trading_runs"] == 0 and summary.existing["trading_runs"] == 1
    assert all(o["run_id"] == "run-1" for o in rest2.tables["trading_orders"])


def test_network_and_server_errors_then_resume(account, caplog: pytest.LogCaptureFixture) -> None:
    """네트워크·서버 오류는 SyncError이고 토큰과 키가 글과 로그에 없다. 다시 돌리면 이어 간다.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """
    account["run"](DAY1)
    rest = FakeRest()

    def server_error(request: HttpRequest):
        if "trading_orders" in request.url and request.method == "POST":
            body = {"code": "XX000", "message": f"bad token {TOKEN} key {KEY}"}
            return HttpResponse(status=500, body=json.dumps(body).encode())
        return None

    rest.fail = server_error
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SyncError) as caught:
        sync_history(account["paths"], alias="paper", client=_client(rest))
    assert "HTTP 500" in str(caught.value) and TOKEN not in str(caught.value) and KEY not in str(caught.value)
    assert len(rest.tables["trading_runs"]) == 1 and rest.tables["trading_orders"] == []

    def offline(request: HttpRequest):
        raise OSError(f"connection reset while sending {TOKEN}")

    rest.fail = offline
    with pytest.raises(SyncError) as caught:
        sync_history(account["paths"], alias="paper", client=_client(rest))
    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None

    rest.fail = None
    summary = sync_history(account["paths"], alias="paper", client=_client(rest))
    assert summary.added["trading_orders"] == 2 and summary.existing["trading_runs"] == 1
    assert TOKEN not in caplog.text and KEY not in caplog.text
    assert TOKEN not in repr(_client(rest)) and KEY not in repr(_client(rest))


def test_sync_command_and_exit_codes(account, capsys: pytest.CaptureFixture[str]) -> None:
    """sync 명령: 로그인 안 됨은 1, 주소 없음은 2, 성공은 0, 건너뛴 회차가 있으면 1. 토큰은 출력에 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    account["run"](DAY1)
    paths = account["paths"]
    rest = FakeRest()
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder), "SUPABASE_URL": URL}

    def run(*argv: str, environ=env) -> int:
        return main(list(argv), environ=environ, http=rest, lookup=lambda name: KEY)

    assert run("sync", "--alias", "paper") == 1
    assert "sign-in" in capsys.readouterr().err
    assert run("sync", "--alias", "paper", environ={"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder)}) == 2
    _session(paths)
    assert run("sync", "--alias", "paper") == 0
    out = capsys.readouterr()
    assert "trading_orders: added 2, already there 0" in out.out
    assert TOKEN not in out.out + out.err
    assert run("sync", "--alias", "paper") == 0
    assert "trading_runs: added 0, already there 1" in capsys.readouterr().out
    assert run("sync", "--alias", "1234567") == 2
    paths.service_days_dir.mkdir(parents=True)
    (paths.service_days_dir / "2026-12-25.json").write_text("{oops", encoding="utf-8")
    account["run"](DAY2)
    assert run("sync", "--alias", "paper") == 1
    assert "skipped run 2026-12-25-daily" in capsys.readouterr().err
    rest.fail = lambda request: (_ for _ in ()).throw(OSError("down"))
    assert run("sync", "--alias", "paper") == 1
    assert "run sync again" in capsys.readouterr().err


def test_sign_in_and_sign_out_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """sign-in은 비밀번호를 묻고 세션 파일을 쓰고, sign-out은 지운다. 세션 파일은 환경 변수로 옮길 수 있다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    session = tmp_path / "elsewhere" / "session.json"
    env = {
        "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "account"),
        "SUPABASE_URL": URL,
        "ROBOFRAMEWORK_SUPABASE_SESSION": str(session),
    }
    seen = []

    def auth(request: HttpRequest) -> HttpResponse:
        seen.append(request)
        if "grant_type=password" in request.url:
            assert json.loads(request.body) == {"email": "a@example.com", "password": "pw-secret"}
            body = {"access_token": TOKEN, "refresh_token": "r1", "expires_in": 3600,
                    "user": {"id": "user-1", "email": "a@example.com"}}
            return HttpResponse(status=200, body=json.dumps(body).encode())
        return HttpResponse(status=204, body=b"")

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, http=auth, lookup=lambda name: KEY,
                    password_prompt=lambda text: "pw-secret")

    assert run("sign-in", "--email", "a@example.com") == 0
    assert session.exists()
    assert run("sign-out") == 0
    assert not session.exists()
    out = capsys.readouterr()
    assert "pw-secret" not in out.out + out.err and TOKEN not in out.out + out.err
    env["ROBOFRAMEWORK_SUPABASE_SESSION"] = "relative.json"
    assert run("sign-out") == 2


def _fill(paths: AccountPaths, client_order_id: str, order_id: str, filled: str, added: str, **extra) -> None:
    values = {
        "day": "2026-12-24", "client_order_id": client_order_id, "order_id": order_id, "original_order_id": None,
        "instrument": {"market": "KR", "asset_class": "stock", "symbol": "000002"}, "side": "sell",
        "filled_quantity": filled, "added_quantity": added, "average_price": "10000", "filled_amount": None,
        "ordered_at": "2026-12-24T00:01:00+00:00", "notified_at": None, "fee": None, "tax": None,
        "estimated_cost": "2150",
    }
    values.update(extra)
    OrderJournal(paths.folder).append("fill", at=DAY2, **values)


def test_fills_upload_once_with_unknown_costs(account) -> None:
    """새 체결은 주문 행을 가리켜 올라가고, 모르는 비용은 null, 어림은 estimated_cost에만. 다시 올려도 한 번.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    paths = account["paths"]
    _fill(paths, "20261224-daily-001", "B1", "100", "100", filled_amount="1000000")
    rest = FakeRest()

    summary = sync_history(paths, alias="paper", client=_client(rest))

    [fill] = rest.tables["trading_fills"]
    sell = next(o for o in rest.tables["trading_orders"] if o["client_order_id"] == "20261224-daily-001")
    assert fill["order_id"] == sell["id"] and fill["account_id"] == sell["account_id"]
    assert {k: fill[k] for k in ("day", "broker_order_id", "original_order_id", "filled_quantity", "added_quantity",
                                 "average_price", "filled_amount", "estimated_cost", "fee", "tax", "ordered_at",
                                 "notified_at")} == {
        "day": "2026-12-24", "broker_order_id": "B1", "original_order_id": None, "filled_quantity": "100",
        "added_quantity": "100", "average_price": "10000", "filled_amount": "1000000", "estimated_cost": "2150",
        "fee": None, "tax": None, "ordered_at": "2026-12-24T00:01:00+00:00", "notified_at": None,
    }
    assert "client_order_id" not in fill and "instrument" not in fill
    assert summary.added["trading_fills"] == 1 and summary.fills_waiting == () and summary.warnings == ()
    again = sync_history(paths, alias="paper", client=_client(rest))
    assert again.added["trading_fills"] == 0 and again.existing["trading_fills"] == 1
    assert len(rest.tables["trading_fills"]) == 1


def test_more_fills_and_amended_order(account) -> None:
    """일부 체결 뒤 더 체결되면 행이 하나 더, 정정 주문은 정정 번호와 원주문 번호로 같은 주문 행을 가리킨다.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    paths = account["paths"]
    _fill(paths, "20261224-daily-001", "B1", "40", "40")
    rest = FakeRest()
    sync_history(paths, alias="paper", client=_client(rest))
    _fill(paths, "20261224-daily-001", "B1", "70", "30")
    _fill(paths, "20261224-daily-001", "B9", "30", "30", original_order_id="B1", fee="15", tax="0")

    summary = sync_history(paths, alias="paper", client=_client(rest))

    rows = rest.tables["trading_fills"]
    assert [(r["broker_order_id"], r["filled_quantity"], r["added_quantity"]) for r in rows] == [
        ("B1", "40", "40"), ("B1", "70", "30"), ("B9", "30", "30")]
    assert len({r["order_id"] for r in rows}) == 1
    assert rows[2]["original_order_id"] == "B1" and rows[2]["fee"] == "15" and rows[2]["tax"] == "0"
    assert summary.added["trading_fills"] == 2 and summary.existing["trading_fills"] == 1


def test_same_order_number_on_another_day_is_another_fill(account) -> None:
    """다른 날 같은 증권사 주문 번호와 같은 누적 수량은 다른 체결이다(열쇠에 날짜가 있다).

    @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
    """
    account["run"](DAY1)
    account["run"](datetime(2026, 12, 28, 0, 0, tzinfo=UTC), weight="0.1")
    paths = account["paths"]
    _fill(paths, "20261224-daily-001", "B1", "100", "100")
    _fill(paths, "20261228-daily-001", "B1", "100", "100", day="2026-12-28")
    rest = FakeRest()

    summary = sync_history(paths, alias="paper", client=_client(rest))

    assert summary.added["trading_fills"] == 2
    assert [r["day"] for r in rest.tables["trading_fills"]] == ["2026-12-24", "2026-12-28"]


def test_numeric_quantities_from_the_server_match(account) -> None:
    """서버가 numeric을 JSON 숫자로 줘도 같은 체결로 본다.

    @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
    """
    account["run"](DAY1)
    paths = account["paths"]
    _fill(paths, "20261224-daily-001", "B1", "100", "100")
    rest = FakeRest()
    sync_history(paths, alias="paper", client=_client(rest))
    for row in rest.tables["trading_fills"]:
        row["filled_quantity"] = 100.0

    again = sync_history(paths, alias="paper", client=_client(rest))

    assert again.added["trading_fills"] == 0 and again.existing["trading_fills"] == 1


def test_old_fills_table_skips_only_fills(account, capsys: pytest.CaptureFixture[str]) -> None:
    """새 표를 적용하기 전에는 체결만 건너뛰고 알리며 나머지는 성공이다. 적용한 뒤 밀린 체결이 올라간다.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    paths = account["paths"]
    _fill(paths, "20261224-daily-001", "B1", "100", "100")
    rest = FakeRest()
    rest.old_fills = True

    summary = sync_history(paths, alias="paper", client=_client(rest))

    assert summary.added["trading_orders"] == 2 and "trading_fills" not in summary.added
    [warning] = summary.warnings
    assert "trading_fills is not migrated yet" in warning and "1 fill rows" in warning
    _session(paths)
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder), "SUPABASE_URL": URL}
    assert main(["sync", "--alias", "paper"], environ=env, http=rest, lookup=lambda name: KEY) == 0
    assert "not migrated yet" in capsys.readouterr().err
    rest.old_fills = False
    later = sync_history(paths, alias="paper", client=_client(rest))
    assert later.added["trading_fills"] == 1 and later.warnings == ()


def test_fill_whose_order_is_not_uploaded_waits(account, capsys: pytest.CaptureFixture[str]) -> None:
    """주문 행이 아직 없는 체결(회차가 끝나지 않음)은 보내지 않고 기다리며, 주문이 올라간 뒤 올라간다.

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    paths = account["paths"]
    journal = OrderJournal(paths.folder)
    journal.append("run_started", at=DAY2, run="2026-12-25-daily", day="2026-12-25")
    journal.append(
        "submitting", at=DAY2, run="2026-12-25-daily", value="100000",
        request={"client_order_id": "20261225-daily-001", "instrument": {"market": "KR", "asset_class": "stock",
                 "symbol": "000002"}, "side": "sell", "quantity": "10", "order_type": "market", "limit_price": None},
    )
    _fill(paths, "20261225-daily-001", "B1", "10", "10", day="2026-12-25")
    rest = FakeRest()

    summary = sync_history(paths, alias="paper", client=_client(rest))

    assert summary.fills_waiting == ("20261225-daily-001",) and rest.tables["trading_fills"] == []
    journal.append("run_finished", at=DAY2, run="2026-12-25-daily", status="done", placed=1)
    later = sync_history(paths, alias="paper", client=_client(rest))
    assert later.fills_waiting == () and later.added["trading_fills"] == 1


def test_sync_uploads_for_one_member_only(account, capsys: pytest.CaptureFixture[str]) -> None:
    """처음 올린 회원이 계좌 폴더의 회원이 되고, 다른 회원으로 로그인하면 아무것도 보내지 않고 1이다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    account["run"](DAY1)
    paths = account["paths"]
    rest = FakeRest()
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder), "SUPABASE_URL": URL}

    def run() -> int:
        return main(["sync", "--alias", "paper"], environ=env, http=rest, lookup=lambda name: KEY)

    _session(paths, "user-1")
    assert run() == 0
    owner = json.loads(paths.owner_file.read_text(encoding="utf-8"))
    assert owner["user_id"] == "user-1" and (paths.owner_file.stat().st_mode & 0o777) == 0o600
    capsys.readouterr()
    _session(paths, "user-2")
    sent = len(rest.requests)

    assert run() == 1

    err = capsys.readouterr().err
    assert "another member" in err and "user-2" not in err and "a@example.com" not in err
    assert len(rest.requests) == sent
    _session(paths, "user-1")
    assert run() == 0
    paths.owner_file.write_text("{oops", encoding="utf-8")
    assert run() == 1
    assert "cannot be read" in capsys.readouterr().err


def test_sign_in_and_sign_out_keep_one_member(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """명령줄도 엔진 API와 같은 회원 확인을 쓴다: 로그아웃 전에 세션의 회원을 정하고, 정하지 못하면 로그아웃하지 않으며,
    다른 회원의 로그인은 지금 세션을 그대로 두고 1, 틀린 이메일 모양은 2, 남은 임시 파일은 다음 로그인이 지운다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    paths = AccountPaths(tmp_path / "account")
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder), "SUPABASE_URL": URL}
    seen: list[HttpRequest] = []

    def auth(request: HttpRequest) -> HttpResponse:
        seen.append(request)
        if "grant_type=password" in request.url:
            email = json.loads(request.body)["email"]
            user = "user-1" if email == "a@example.com" else "user-2"
            body = {"access_token": f"{TOKEN}-{user}", "refresh_token": "r1", "expires_in": 3600,
                    "user": {"id": user, "email": email}}
            return HttpResponse(status=200, body=json.dumps(body).encode())
        return HttpResponse(status=204, body=b"")

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, http=auth, lookup=lambda name: KEY,
                    password_prompt=lambda text: "pw-secret")

    _session(paths, "user-1")  # 세션은 있고 회원 파일은 없음
    paths.folder.chmod(0o500)
    try:
        assert run("sign-out") == 1
    finally:
        paths.folder.chmod(0o700)
    assert paths.supabase_session_file.exists() and not paths.owner_file.exists()
    assert not any("logout" in request.url for request in seen)
    assert run("sign-out") == 0
    assert json.loads(paths.owner_file.read_text(encoding="utf-8"))["user_id"] == "user-1"
    assert not paths.supabase_session_file.exists()
    capsys.readouterr()

    assert run("sign-in", "--email", "b@example.com") == 1
    assert "another member" in capsys.readouterr().err
    assert not paths.supabase_session_file.exists()
    assert seen[-1].url.endswith("/logout?scope=local")
    for shape in ("a@@b.c", "@b.c", "a@.c", "a@b.", "a@b@c.d"):
        assert run("sign-in", "--email", shape) == 2
    stale = paths.folder / ".supabase_session.json.signin-0123456789abcdef"
    stale.write_text("{}", encoding="utf-8")
    assert run("sign-in", "--email", "a@example.com") == 0
    out = capsys.readouterr().out
    assert "signed in" in out and "now owns" not in out
    assert list(paths.folder.glob(".supabase_session.json.signin-*")) == []
    paths.owner_file.unlink()
    paths.supabase_session_file.unlink()
    assert run("sign-in", "--email", "b@example.com") == 0
    assert "this member now owns the account folder" in capsys.readouterr().out


def test_sync_signs_in_again_and_keeps_secrets_out_of_errors(
    account, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """갱신이 거부되면 sync가 저장된 이메일·비밀번호로 다시 로그인해 이어 올리고, 멈출 때 표준 오류에 이메일·비밀번호·토큰이 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    caplog.set_level(logging.DEBUG)
    account["run"](DAY1)
    paths = account["paths"]
    rest = FakeRest()
    secrets = {"SUPABASE_PUBLISHABLE_KEY": KEY, "SUPABASE_EMAIL": "stored@example.com",
               "SUPABASE_PASSWORD": "stored-pw-SECRET"}
    grants: list[str] = []

    def http(request: HttpRequest) -> HttpResponse:
        if "/auth/v1/" not in request.url:
            return rest(request)
        grants.append(request.url)
        body = json.loads(request.body) if request.body else {}
        if "grant_type=refresh_token" in request.url:
            return HttpResponse(status=400, body=json.dumps({"error_code": "refresh_token_not_found"}).encode())
        if "grant_type=password" in request.url:
            if body["password"] != "stored-pw-SECRET":
                return HttpResponse(status=400, body=json.dumps({"error_code": "invalid_credentials",
                                                                 "msg": "Invalid login credentials"}).encode())
            answer = {"access_token": TOKEN, "refresh_token": "refresh-new-SECRET", "expires_in": 3600,
                      "user": {"id": "user-1", "email": "stored@example.com"}}
            return HttpResponse(status=200, body=json.dumps(answer).encode())
        return HttpResponse(status=204, body=b"")

    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder), "SUPABASE_URL": URL}

    def run() -> int:
        return main(["sync", "--alias", "paper"], environ=env, http=http, lookup=lambda name: secrets.get(name))

    _session(paths, "user-1")
    session = json.loads(paths.supabase_session_file.read_text(encoding="utf-8"))
    session["expires_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    paths.supabase_session_file.write_text(json.dumps(session), encoding="utf-8")

    assert run() == 0
    assert "session: signed_in_again" in capsys.readouterr().out
    assert len(rest.tables["trading_runs"]) == 1
    paths.supabase_session_file.unlink()
    secrets["SUPABASE_PASSWORD"] = "bad-pw-SECRET"
    assert run() == 1
    err = capsys.readouterr().err
    last = err.strip().splitlines()[-1]
    assert last.startswith("stopped: wrong_password: ")
    for text in (err, caplog.text):
        for secret in ("stored@example.com", "stored-pw-SECRET", "bad-pw-SECRET", "SECRET", TOKEN, "user-1"):
            assert secret not in text, secret


# 처음 SQL(20261225000000_trading_history.sql)이 받은 상태들. auto_off가 없다.
FIRST_STATUSES = {status.value for status in RunStatus} - {"auto_off"}


def _switch(paths: AccountPaths, enabled: bool, at: datetime) -> None:
    set_auto_switch(paths, enabled=enabled, by="command", reason=None, at=at)


def test_auto_off_runs_wait_for_the_migration(account) -> None:
    """표가 auto_off를 받기 전에는 꺼진 날과 주문 도중 꺼진 날의 회차와 그 주문만 미루고 경고한다(0).
    다른 회차·주문·평가·체결은 올리고, SQL을 적용한 뒤의 올리기에서 미룬 것을 채운다.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """
    paths, broker = account["paths"], account["broker"]
    _switch(paths, False, DAY1)
    assert account["run"](DAY1).status is RunStatus.AUTO_OFF  # 꺼진 날
    day2 = DAY1 + timedelta(days=1)
    _switch(paths, True, day2)
    broker.on_place = lambda request: _switch(paths, False, day2)
    mid = account["run"](day2)  # 주문 도중 꺼진 날: 매도만 나감
    assert mid.status is RunStatus.AUTO_OFF and len(mid.orders) == 1
    broker.on_place = None
    day3 = DAY1 + timedelta(days=2)
    _switch(paths, True, day3)
    assert account["run"](day3).status is RunStatus.DONE  # 정상 회차(매수)
    # 두 날의 체결(꺼진 날의 매도 B1, 정상 회차의 매수 B2)을 기록에 더한다.
    journal = OrderJournal(paths.folder)
    for day, order_id, request in ((day2, "B1", broker.placed[0]), (day3, "B2", broker.placed[1])):
        broker.fill_summaries = [OrderFillSummary(
            order_id=order_id, instrument=request.instrument, side=request.side, filled_quantity=request.quantity,
            average_price=Decimal(10_000), filled_amount=request.quantity * 10_000, ordered_at=day)]  # fmt: skip
        record_fills(journal, broker, day=day.astimezone(SEOUL).date(), cost_model=ZeroCostModel(), at=day)
    rest = FakeRest()
    rest.run_statuses = set(FIRST_STATUSES)

    before = sync_history(paths, alias="paper", client=_client(rest))
    assert len(rest.tables["trading_fills"]) == 1 and len(before.fills_waiting) == 1  # 미룬 주문의 체결은 기다림

    assert [r["run_id"] for r in rest.tables["trading_runs"]] == ["2026-12-26-daily"]
    assert len(rest.tables["trading_orders"]) == 1 and before.skipped == ()
    assert [w for w in before.warnings if "does not accept auto_off yet" in w and "2 runs" in w]
    assert before.added["trading_runs"] == 1 and before.added["account_valuations"] >= 1
    again = sync_history(paths, alias="paper", client=_client(rest))  # 되풀이해도 같은 경고, 멈춤 아님
    assert again.skipped == () and again.added["trading_runs"] == 0

    rest.run_statuses.add("auto_off")  # SQL을 적용함
    after = sync_history(paths, alias="paper", client=_client(rest))

    runs = {r["run_id"]: r["status"] for r in rest.tables["trading_runs"]}
    assert runs == {"2026-12-24-daily": "auto_off", "2026-12-25-daily": "auto_off", "2026-12-26-daily": "done"}
    assert len(rest.tables["trading_orders"]) == 2 and after.warnings == () and after.fills_waiting == ()
    assert len(rest.tables["trading_fills"]) == 2
    assert after.added["trading_runs"] == 2 and after.existing["trading_runs"] == 1
    assert after.added["trading_orders"] == 1
    third = sync_history(paths, alias="paper", client=_client(rest))
    assert third.added["trading_runs"] == 0 and third.existing["trading_runs"] == 3


def test_a_wrong_status_that_is_not_late_still_stops(account) -> None:
    """auto_off가 아닌 회차가 제약에 걸리면 지금처럼 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """
    account["run"](DAY1)
    rest = FakeRest()
    rest.run_statuses = {"halted"}
    with pytest.raises(SyncError, match="23514"):
        sync_history(account["paths"], alias="paper", client=_client(rest))


def test_every_run_status_is_in_the_sql_files() -> None:
    """RunStatus의 값이 모두 Supabase SQL 파일들의 trading_runs 상태 목록에 있다.

    WRONG_ACCOUNT와 LIVE_REFUSED는 뺀다. 모의의 기록에 적히지 않고 실전의 기록은 올리지 않는다(8.1).

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    import re

    root = Path(__file__).resolve().parents[4]
    texts = [path.read_text(encoding="utf-8") for path in sorted((root / "supabase" / "migrations").glob("*.sql"))]
    assert texts
    literals = set(re.findall(r"'([a-z_]+)'", "\n".join(texts)))
    missing = sorted(status.value for status in RunStatus if status.value not in literals | {RunStatus.WRONG_ACCOUNT.value, RunStatus.LIVE_REFUSED.value})
    assert missing == []
