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

from roboframework.allocation import ZeroCostModel
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.models import TargetWeights
from roboframework.risk import RiskGate
from roboframework.trading import OrderJournal, OrderRunner
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main
from roboframework.trading.history import (
    PostgrestClient,
    SyncError,
    mask_long_numbers,
    sync_history,
)
from roboframework.trading.results import result_record, write_result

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
}


class FakeRest:
    """메모리 안의 PostgREST. 겹치는 행은 409(23505), 읽기는 limit·offset으로 나눈다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def __init__(self) -> None:
        self.tables: dict[str, list[dict]] = {name: [] for name in UNIQUE}
        self.requests: list[HttpRequest] = []
        self.fail: object = None
        self.before_post = None
        self.page = 1000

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
        rows = [
            row for row in self.tables[table]
            if all(str(row.get(name)) == value.removeprefix("eq.") for name, value in query.items())
        ]
        page = rows[offset : offset + min(limit, self.page)]
        return _ok([{c: row.get(c) for c in columns} for row in page])

    def _post(self, table: str, rows: list[dict]) -> HttpResponse:
        added = []
        for row in rows:
            assert "user_id" not in row
            if self._exists(table, row):
                return HttpResponse(status=409, body=json.dumps({"code": "23505", "message": "duplicate key"}).encode())
            added.append({"id": str(uuid.uuid4()), **row})
        if table == "trading_orders":
            run_ids = {row["id"] for row in self.tables["trading_runs"]}
            assert all(row["run_id"] in run_ids for row in added)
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

    return {"paths": paths, "broker": broker, "run": run}


def _client(rest: FakeRest) -> PostgrestClient:
    return PostgrestClient(url=URL, publishable_key=KEY, access_token=lambda: TOKEN, http=rest)


def _session(paths: AccountPaths) -> None:
    paths.folder.mkdir(parents=True, exist_ok=True)
    paths.supabase_session_file.write_text(
        json.dumps({
            "access_token": TOKEN,
            "refresh_token": "refresh-abc",
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "user": {"id": "user-1", "email": "a@example.com", "email_confirmed_at": None, "created_at": None},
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
    assert summary.added == {"trading_accounts": 1, "trading_runs": 1, "trading_orders": 2, "account_valuations": 1}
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
    assert again.existing == {"trading_accounts": 1, "trading_runs": 1, "trading_orders": 2, "account_valuations": 1}
    account["run"](DAY2, weight="0.4")
    rest.page = 1
    later = sync_history(account["paths"], alias="paper", client=_client(rest))
    assert later.added["trading_runs"] == 1 and later.added["account_valuations"] == 1
    assert [r["run_id"] for r in rest.tables["trading_runs"]] == ["2026-12-24-daily", "2026-12-25-daily"]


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


def test_fill_lines_are_not_uploaded(account) -> None:
    """fill 줄이 든 기록도 올리지만 trading_fills에는 아무것도 보내지 않는다(표가 바뀔 때까지).

    @doc: knowledge/semantic/design/EngineTrading.md#972-표와-열의-대응
    """
    account["run"](DAY1)
    OrderJournal(account["paths"].folder).append(
        "fill", at=DAY2, day="2026-12-24", client_order_id="20261224-daily-001", order_id="B1",
        original_order_id=None, filled_quantity="100", added_quantity="100", average_price="10000",
    )
    rest = FakeRest()

    summary = sync_history(account["paths"], alias="paper", client=_client(rest))

    assert summary.added["trading_orders"] == 2
    assert all("trading_fills" not in request.url for request in rest.requests)
