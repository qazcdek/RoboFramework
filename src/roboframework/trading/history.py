"""사용자 컴퓨터의 주문 기록을 Supabase 투자 이력 표에 올린다.

@doc: knowledge/semantic/design/EngineTrading.md#97-투자-이력-올리기
"""

import json
import logging
import re
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from roboframework.market import Currency
from roboframework.marketdata.http import HttpRequest, HttpResponse, send_request, urllib_http
from roboframework.marketdata.source import MarketDataError
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import OrderJournal
from roboframework.trading.records import decode_instrument, decode_snapshot

_LOG = logging.getLogger(__name__)
_LONG_NUMBER = re.compile(r"\d{6,}")
_BROKER = "kis"
_SELECT_PAGE = 1000
_INSERT_BATCH = 500
_UNIQUE_VIOLATION = "23505"
_CHECK_VIOLATION = "23514"
# 표의 상태 제약이 늦게 받아들인 회차 상태. 거절되면 그 회차만 미룬다.
_LATE_STATUSES = frozenset({"auto_off"})
# 없는 열이나 표: PostgreSQL 42703·42P01, PostgREST PGRST204·PGRST205.
_MISSING_SCHEMA = frozenset({"42703", "42P01", "PGRST204", "PGRST205"})
_APPROVALS = frozenset({"approved", "rejected", "expired"})
_ZERO = Decimal(0)

ACCOUNTS_TABLE = "trading_accounts"
RUNS_TABLE = "trading_runs"
ORDERS_TABLE = "trading_orders"
VALUATIONS_TABLE = "account_valuations"
FILLS_TABLE = "trading_fills"
_FILL_COLUMNS = (
    "day",
    "original_order_id",
    "added_quantity",
    "average_price",
    "filled_amount",
    "estimated_cost",
    "fee",
    "tax",
    "ordered_at",
    "notified_at",
)


class SyncError(Exception):
    """투자 이력을 올리지 못했다. 메시지에 토큰과 키가 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """


class _Conflict(SyncError):
    pass


class _MissingSchema(SyncError):
    pass


class _CheckViolation(SyncError):
    pass


def mask_long_numbers(text: str) -> str:
    """숫자가 여섯 자리 이상 이어진 곳을 ***로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#974-가리기
    """
    return _LONG_NUMBER.sub("***", text)


@dataclass(frozen=True, slots=True)
class SyncSummary:
    """표마다 더한 행과 이미 있던 행의 수, 건너뛴 회차, 올리지 않은 평가의 날.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """

    added: Mapping[str, int]
    existing: Mapping[str, int]
    skipped: tuple[tuple[str, str], ...] = ()
    unvalued: tuple[date, ...] = ()
    warnings: tuple[str, ...] = ()
    fills_waiting: tuple[str, ...] = ()


class PostgrestClient:
    """Supabase PostgREST(`/rest/v1/<표>`)를 부르는 작은 연결. 토큰은 부를 때마다 받는다.

    @doc: knowledge/semantic/design/EngineTrading.md#976-로그인과-실패
    """

    def __init__(
        self,
        *,
        url: str,
        publishable_key: str,
        access_token: Callable[[], str],
        http: Callable[[HttpRequest], HttpResponse] | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._key = publishable_key
        self._access_token = access_token
        self._http = http or urllib_http
        self._secrets: tuple[str, ...] = (publishable_key,)

    def __repr__(self) -> str:
        return f"PostgrestClient(url={self._url})"

    def select_all(self, table: str, columns: str, filters: Mapping[str, str]) -> list[dict[str, Any]]:
        """조건에 맞는 행을 기본 키 순서대로 1,000행씩 읽는다.

        @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
        """
        rows: list[dict[str, Any]] = []
        while True:
            query = {"select": columns, **filters, "order": "id.asc", "limit": str(_SELECT_PAGE), "offset": str(len(rows))}
            page = self._call("GET", table, query, None)
            # 서버의 최대 행 수가 limit보다 작을 수 있으므로 빈 쪽이 올 때까지 읽는다.
            if not page:
                return rows
            rows.extend(page)

    def insert(self, table: str, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """행을 500행씩 더하고 새 행을 돌려준다. 겹치면 _Conflict다.

        @doc: knowledge/semantic/design/EngineTrading.md#973-중복-없음
        """
        added: list[dict[str, Any]] = []
        for start in range(0, len(rows), _INSERT_BATCH):
            added.extend(self._call("POST", table, {}, list(rows[start : start + _INSERT_BATCH])))
        return added

    def _call(
        self, method: str, table: str, query: Mapping[str, str], body: list[Mapping[str, Any]] | None
    ) -> list[dict[str, Any]]:
        token = self._access_token()
        self._secrets = (self._key, token)
        headers = {"apikey": self._key, "authorization": f"Bearer {token}", "accept": "application/json"}
        if body is not None:
            headers["content-type"] = "application/json"
            headers["prefer"] = "return=representation"
        suffix = f"?{urllib.parse.urlencode(query, quote_via=urllib.parse.quote)}" if query else ""
        request = HttpRequest(
            method=method,
            url=f"{self._url}/rest/v1/{table}{suffix}",
            headers=headers,
            body=None if body is None else json.dumps(body).encode(),
        )
        label = f"{method} {table}"
        problem = None
        try:
            response = send_request(self._http, request, label=label, hide=self._hide)
        except MarketDataError as error:
            problem = self._hide(str(error))
        if problem is not None:
            raise SyncError(f"{label} failed: {problem}")
        payload = _json(response.body)
        if not 200 <= response.status < 300:
            details = payload if isinstance(payload, dict) else {}
            code = details.get("code")
            text = " ".join(self._hide(str(part)) for part in (code, details.get("message")) if part)
            _LOG.info("%s failed: HTTP %d %s", label, response.status, self._hide(str(code or "")))
            error_class: type[SyncError] = SyncError
            if response.status == 409 and code == _UNIQUE_VIOLATION:
                error_class = _Conflict
            elif code in _MISSING_SCHEMA:
                error_class = _MissingSchema
            elif code == _CHECK_VIOLATION:
                error_class = _CheckViolation
            raise error_class(f"{label} failed: HTTP {response.status} {text}".rstrip())
        if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
            raise SyncError(f"{label} answered with an unexpected body")
        _LOG.debug("%s answered %d with %d rows", label, response.status, len(payload))
        return payload

    def _hide(self, text: str) -> str:
        for value in self._secrets:
            if value:
                text = text.replace(value, "***")
        return text


@dataclass(slots=True)
class _Run:
    run_id: str
    day: str
    started_at: str
    status: str = ""
    placed: int = 0
    finished_at: str | None = None
    after: dict[str, Any] | None = None
    prices: list[dict[str, Any]] | None = None


@dataclass(slots=True)
class _Local:
    mode: str
    runs: list[dict[str, Any]] = field(default_factory=list)
    orders: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    valuations: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    unvalued: list[date] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fills: list[dict[str, Any]] = field(default_factory=list)


def sync_history(paths: AccountPaths, *, alias: str, client: PostgrestClient) -> SyncSummary:
    """계좌 폴더의 끝난 회차, 주문, 평가 가운데 표에 없는 것만 올린다.

    @doc: knowledge/semantic/design/EngineTrading.md#97-투자-이력-올리기
    """
    _check_alias(alias)
    journal = OrderJournal(paths.folder)
    with journal.lock():
        records = journal.records()
    try:
        local = _collect(records, paths)
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise SyncError(f"journal has a record of the wrong shape: {type(error).__name__}") from None
    added: dict[str, int] = {}
    existing: dict[str, int] = {}
    account_id = _account(client, alias, local.mode, added, existing)
    runs = [{"account_id": account_id, **row} for row in local.runs]
    run_ids = _upload(
        client,
        RUNS_TABLE,
        "id,run_id",
        "run_id",
        account_id,
        [row for row in runs if row["status"] not in _LATE_STATUSES],
        added,
        existing,
    )
    late = [row for row in runs if row["status"] in _LATE_STATUSES]
    if late:
        late_added: dict[str, int] = {}
        late_existing: dict[str, int] = {}
        try:
            run_ids = _upload(client, RUNS_TABLE, "id,run_id", "run_id", account_id, late, late_added, late_existing)
        except _CheckViolation:
            # 상태를 더하는 SQL을 아직 적용하지 않았다. 다른 상태로 바꾸지 않고 다음 sync까지 미룬다.
            statuses = ", ".join(sorted({row["status"] for row in late}))
            local.warnings.append(
                f"{RUNS_TABLE} does not accept {statuses} yet (apply the migration that adds it); "
                f"{len(late)} runs and their orders are kept in the journal and will be uploaded by a later sync"
            )
        else:
            added[RUNS_TABLE] += late_added[RUNS_TABLE]
            # 둘째 조회는 앞의 회차까지 다 보므로 이미 있던 수는 그것으로 다시 센다.
            existing[RUNS_TABLE] = len({row["run_id"] for row in runs} & run_ids.keys()) - added[RUNS_TABLE]
    orders = [
        {"account_id": account_id, "run_id": run_ids[run], **row} for run, row in local.orders if run in run_ids
    ]
    order_ids = _upload(
        client, ORDERS_TABLE, "id,client_order_id", "client_order_id", account_id, orders, added, existing
    )
    valuations = [{"account_id": account_id, **row} for row in local.valuations]
    _upload(client, VALUATIONS_TABLE, "id,day", "day", account_id, valuations, added, existing)
    waiting = _upload_fills(client, account_id, local, order_ids, added, existing)
    return SyncSummary(
        added=added,
        existing=existing,
        skipped=tuple(local.skipped),
        unvalued=tuple(local.unvalued),
        warnings=tuple(local.warnings),
        fills_waiting=waiting,
    )


def _upload_fills(
    client: PostgrestClient,
    account_id: str,
    local: _Local,
    order_ids: Mapping[str, str],
    added: dict[str, int],
    existing: dict[str, int],
) -> tuple[str, ...]:
    """체결 줄 가운데 주문 행이 있는 것을 올리고, 주문 행을 기다리는 주문 ID를 돌려준다."""
    rows = []
    waiting: list[str] = []
    for fill in local.fills:
        order_row = order_ids.get(fill["client_order_id"])
        if order_row is None:
            if fill["client_order_id"] not in waiting:
                waiting.append(fill["client_order_id"])
            continue
        row = {
            "account_id": account_id,
            "order_id": order_row,
            "broker_order_id": fill["order_id"],
            "filled_quantity": fill["filled_quantity"],
        }
        row.update({column: fill.get(column) for column in _FILL_COLUMNS})
        rows.append(row)
    try:
        _upload(
            client,
            FILLS_TABLE,
            "id,day,broker_order_id,filled_quantity",
            _fill_key,
            account_id,
            rows,
            added,
            existing,
        )
    except _MissingSchema:
        added.pop(FILLS_TABLE, None)
        existing.pop(FILLS_TABLE, None)
        local.warnings.append(
            f"{FILLS_TABLE} is not migrated yet (apply 20261226000000_order_fill_summaries.sql); "
            f"{len(rows)} fill rows are kept in the journal and will be uploaded by a later sync"
        )
    return tuple(waiting)


def _fill_key(row: Mapping[str, Any]) -> tuple[str, str, Decimal] | None:
    day, order_id, quantity = row.get("day"), row.get("broker_order_id"), row.get("filled_quantity")
    if not isinstance(day, str) or not isinstance(order_id, str):
        return None
    if isinstance(quantity, bool) or not isinstance(quantity, str | int | Decimal):
        return None
    try:
        return day, order_id, Decimal(quantity).normalize()
    except ArithmeticError:
        return None


def _check_alias(alias: object) -> None:
    if not isinstance(alias, str):
        raise TypeError(f"alias must be a string, got {type(alias).__name__}")
    if not 1 <= len(alias) <= 40 or alias != alias.strip():
        raise ValueError("alias must be 1 to 40 characters without surrounding spaces")
    if _LONG_NUMBER.search(alias):
        raise ValueError("alias must not contain six or more digits in a row (no account numbers)")


def _account(
    client: PostgrestClient, alias: str, mode: str, added: dict[str, int], existing: dict[str, int]
) -> str:
    filters = {"alias": f"eq.{alias}"}
    rows = client.select_all(ACCOUNTS_TABLE, "id,mode,broker", filters)
    added[ACCOUNTS_TABLE], existing[ACCOUNTS_TABLE] = 0, 1
    if not rows:
        try:
            rows = client.insert(ACCOUNTS_TABLE, [{"broker": _BROKER, "mode": mode, "alias": alias}])
            added[ACCOUNTS_TABLE], existing[ACCOUNTS_TABLE] = 1, 0
        except _Conflict:
            rows = client.select_all(ACCOUNTS_TABLE, "id,mode,broker", filters)
    if len(rows) != 1 or not isinstance(rows[0].get("id"), str):
        raise SyncError(f"{ACCOUNTS_TABLE} answered with an unexpected body")
    if rows[0].get("mode") != mode:
        raise SyncError(f"account alias {alias!r} is a {rows[0].get('mode')} account, but this journal is {mode}")
    return rows[0]["id"]


def _upload(
    client: PostgrestClient,
    table: str,
    columns: str,
    key: str | Callable[[Mapping[str, Any]], Any],
    account_id: str,
    rows: list[dict[str, Any]],
    added: dict[str, int],
    existing: dict[str, int],
) -> dict[Any, str]:
    """없는 행만 더하고 열쇠 → 행 id 표를 돌려준다. 열쇠는 열 이름이나 행에서 열쇠를 내는 함수다."""
    key_of = _column_key(key) if isinstance(key, str) else key
    found = _ids(client.select_all(table, columns, {"account_id": f"eq.{account_id}"}), table, key_of)
    unique: dict[Any, dict[str, Any]] = {}
    for row in rows:
        unique.setdefault(key_of(row), row)
    wanted = set(unique)
    existing[table] = len(wanted & found.keys())
    added[table] = 0
    for attempt in range(2):
        missing = [row for value, row in unique.items() if value not in found]
        if not missing:
            break
        try:
            new = _ids(client.insert(table, missing), table, key_of)
        except _Conflict:
            if attempt == 1:
                raise
            found = _ids(client.select_all(table, columns, {"account_id": f"eq.{account_id}"}), table, key_of)
            existing[table] = len(wanted & found.keys())
            continue
        added[table] += len(new)
        found.update(new)
        break
    return found


def _column_key(column: str) -> Callable[[Mapping[str, Any]], str | None]:
    def key_of(row: Mapping[str, Any]) -> str | None:
        value = row.get(column)
        return value if isinstance(value, str) else None

    return key_of


def _ids(
    rows: Iterable[dict[str, Any]], table: str, key_of: Callable[[Mapping[str, Any]], Any]
) -> dict[Any, str]:
    ids = {}
    for row in rows:
        value, row_id = key_of(row), row.get("id")
        if value is None or not isinstance(row_id, str):
            raise SyncError(f"{table} answered with an unexpected body")
        ids[value] = row_id
    return ids


def _collect(records: list[dict[str, Any]], paths: AccountPaths) -> _Local:
    mode = None
    runs: dict[str, _Run] = {}
    submitting: list[dict[str, Any]] = []
    placed: dict[str, dict[str, Any]] = {}
    fills: list[dict[str, Any]] = []
    for record in records:
        kind, run = record["type"], record.get("run")
        if kind == "adopted":
            mode = record["snapshot"]["mode"]
        elif kind == "run_started":
            runs[run] = _Run(run_id=run, day=record["day"], started_at=record["at"])
        elif kind == "run_finished" and run in runs:
            runs[run].status, runs[run].placed, runs[run].finished_at = (
                record["status"],
                int(record["placed"]),
                record["at"],
            )
        elif kind == "snapshot" and run in runs and record.get("phase") == "after":
            runs[run].after = record["snapshot"]
        elif kind == "account_state" and run in runs:
            runs[run].prices = record["state"].get("last_prices", [])
        elif kind == "submitting":
            submitting.append(record)
        elif kind == "placed":
            placed[record["client_order_id"]] = record["order"]
        elif kind == "fill":
            fills.append(_fill(record))
    if mode is None:
        raise SyncError("the account is not adopted yet; nothing to upload")
    if mode != "paper":
        raise SyncError(f"refusing to upload a {mode} account; only paper accounts are uploaded (S43)")
    local = _Local(mode=mode, fills=fills)
    finished = {}
    for run in runs.values():
        if run.finished_at is None:
            continue
        approval = _approval(paths, run, local)
        if approval is None:
            continue
        result = _result(paths, run.run_id, local)
        local.runs.append(
            {
                "run_id": run.run_id,
                "day": run.day,
                "status": run.status,
                "dry_run": bool(result.get("dry_run", False)),
                "approval": approval,
                "placed_count": run.placed,
                "message": mask_long_numbers(str(result.get("message") or "")),
                "started_at": run.started_at,
                "finished_at": run.finished_at,
            }
        )
        finished[run.run_id] = run
    for record in submitting:
        if record.get("run") in finished:
            local.orders.append((record["run"], _order(record, placed.get(record["request"]["client_order_id"]))))
    _valuations(finished, local)
    return local


def _approval(paths: AccountPaths, run: _Run, local: _Local) -> str | None:
    path = paths.service_days_dir / f"{run.day}.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "not_required"
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        local.skipped.append((run.run_id, f"service state file {path.name} cannot be read"))
        return None
    if not isinstance(state, dict) or not isinstance(state.get("approval_needed"), bool | None):
        local.skipped.append((run.run_id, f"service state file {path.name} has a wrong shape"))
        return None
    if not state.get("approval_needed"):
        return "not_required"
    approval = state.get("approval")
    if approval not in _APPROVALS:
        local.skipped.append((run.run_id, f"approval was needed but the answer is {approval!r}"))
        return None
    return approval


def _result(paths: AccountPaths, run_id: str, local: _Local) -> dict[str, Any]:
    path = paths.results_dir / f"{run_id}.json"
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        result = None
    if not isinstance(result, dict) or result.get("run_id") != run_id:
        local.warnings.append(f"result file {path.name} cannot be read; the message is left empty")
        return {}
    return result


def _order(record: dict[str, Any], order: dict[str, Any] | None) -> dict[str, Any]:
    request = record["request"]
    instrument = request["instrument"]
    row = {
        "client_order_id": request["client_order_id"],
        "market": instrument["market"],
        "symbol": instrument["symbol"],
        "asset_class": instrument["asset_class"],
        "side": request["side"],
        "quantity": request["quantity"],
        "order_type": request["order_type"],
        "limit_price": request.get("limit_price"),
        "order_value": record.get("value"),
        "submitted_at": record["at"],
    }
    if order is not None:
        row["broker_order_id"] = order["order_id"]
        row["submitted_status"] = order["status"]
    return row


def _fill(record: dict[str, Any]) -> dict[str, Any]:
    """fill 줄에서 체결 행에 쓸 값을 꺼낸다. 수량·금액은 Decimal의 글로 다시 쓴다."""
    for name in ("client_order_id", "order_id", "day", "ordered_at"):
        if not isinstance(record[name], str):
            raise TypeError(f"{name} must be str")
    values = {name: record[name] for name in ("client_order_id", "order_id", "day", "ordered_at")}
    for name in ("filled_quantity", "added_quantity", "average_price", "estimated_cost"):
        values[name] = str(Decimal(record[name]))
    for name in ("filled_amount", "fee", "tax"):
        value = record.get(name)
        values[name] = None if value is None else str(Decimal(value))
    for name in ("original_order_id", "notified_at"):
        value = record.get(name)
        if value is not None and not isinstance(value, str):
            raise TypeError(f"{name} must be str or null")
        values[name] = value
    return values


def _valuations(finished: Mapping[str, _Run], local: _Local) -> None:
    last: dict[str, _Run] = {}
    for run in finished.values():
        last[run.day] = run
    for day, run in sorted(last.items()):
        value = None if run.after is None or run.prices is None else _value(run.after, run.prices)
        if value is None:
            local.unvalued.append(date.fromisoformat(day))
            continue
        cash, holdings, taken_at = value
        local.valuations.append(
            {"day": day, "cash": str(cash), "holdings_value": str(holdings), "taken_at": taken_at}
        )


def _value(after: dict[str, Any], prices: list[dict[str, Any]]) -> tuple[Decimal, Decimal, str] | None:
    snapshot = decode_snapshot(after)
    table = {decode_instrument(item["instrument"]): Decimal(item["value"]) for item in prices}
    cash = sum((b.cash for b in snapshot.balances if b.currency is Currency.KRW), _ZERO)
    holdings = _ZERO
    for position in snapshot.positions:
        if position.instrument.currency is not Currency.KRW:
            continue
        price = table.get(position.instrument)
        if price is None:
            return None
        holdings += position.quantity * price * position.instrument.multiplier
    return cash, holdings, datetime.isoformat(snapshot.taken_at)


def _json(body: bytes) -> object:
    try:
        # numeric 열이 JSON 숫자로 와도 반올림 없이 견주도록 Decimal로 읽는다.
        return json.loads(body.decode("utf-8"), parse_float=Decimal) if body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
