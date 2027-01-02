"""주문 기록, 목표 파일, 위험 관리 파일을 잠그지 않고 읽어 응답의 값을 만든다.

@doc: knowledge/semantic/design/EngineApi.md#2-응답-예시
@doc: knowledge/semantic/design/EngineApi.md#33-자료의-상태
"""

import json
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.risk.limits import RiskLimits
from roboframework.market import Currency, Instrument, Market
from roboframework.risk import RiskSettingsError, load_settings
from roboframework.risk.emergency import halt_state, read_halt_note
from roboframework.trading.journal import JOURNAL_FILE_NAME, JournalError, view_records
from roboframework.trading.prices import StalePricesError, read_market
from roboframework.trading.records import decode_instrument, decode_snapshot
from roboframework.trading.targets import TargetsError, validate_target_header

_SEOUL = ZoneInfo("Asia/Seoul")
_ZERO = Decimal(0)
_TARGET_NAME = re.compile(r"\d{4}-\d{2}-\d{2}\.json")
_NOTE_LIMIT = 200


class BrokenData(Exception):
    """읽은 자료가 깨졌다. 글에는 파일 이름과 까닭만 있다.

    @doc: knowledge/semantic/design/EngineApi.md#33-자료의-상태
    """


def plain(value: Decimal | int | None) -> str | None:
    """Decimal을 꼬리 0 없는 글로 바꾼다. None은 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#1-원칙
    """
    if value is None:
        return None
    text = format(Decimal(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def read_journal(folder: Path) -> list[dict[str, Any]]:
    """주문 기록의 줄을 잠그지 않고 읽는다. 쓰는 중이라 끊긴 마지막 줄 하나는 뺀다.

    줄마다 따로 UTF-8로 풀므로 한글 중간에서 끊긴 마지막 줄도 뺄 수 있다. 다 읽은 뒤
    주문 구성 요소와 같은 규칙(view_records)으로 모양을 보고, 틀리면 BrokenData다.

    @doc: knowledge/semantic/design/EngineApi.md#1-원칙
    @doc: knowledge/semantic/design/EngineApi.md#33-자료의-상태
    """
    path = folder / JOURNAL_FILE_NAME
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return []
    except OSError as error:
        raise BrokenData(f"{JOURNAL_FILE_NAME} cannot be read: {type(error).__name__}") from None
    # 마지막 원소는 줄바꿈 뒤의 빈 바이트이거나 아직 다 쓰지 않은 줄이다.
    lines = content.split(b"\n")[:-1]
    records = []
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BrokenData(f"{JOURNAL_FILE_NAME} line {number} is not JSON") from None
        if not isinstance(record, dict) or not isinstance(record.get("type"), str):
            raise BrokenData(f"{JOURNAL_FILE_NAME} line {number} has no type")
        records.append(record)
    try:
        view_records(records)
    except JournalError as error:
        raise BrokenData(str(error)) from None
    return records


def _seoul_day(text: str) -> date:
    return datetime.fromisoformat(text).astimezone(_SEOUL).date()


def account(
    records: list[dict[str, Any]],
    data_dir: Path | None,
    now: datetime,
    names: Mapping[str, str] | None = None,
    *,
    us_paper_folder: Path | None = None,
) -> dict[str, Any]:
    """마지막 계좌 조회와 최근가로 센 계좌 상태(2.2).

    @doc: knowledge/semantic/design/EngineApi.md#22-get-v1account
    @doc: knowledge/semantic/design/EngineApi.md#2311-경로
    """
    found = None
    run_of_found = None
    for record in records:
        if record["type"] == "adopted":
            found, run_of_found = record["snapshot"], None
        elif record["type"] == "snapshot":
            found, run_of_found = record["snapshot"], record.get("run")
    if found is None:
        return empty_account()
    try:
        snapshot = decode_snapshot(found)
        prices, prices_as_of = _journal_prices(records, run_of_found)
        if data_dir is not None:
            try:
                market = read_market(data_dir, now.astimezone(_SEOUL).date())
            except (StalePricesError, OSError, ValueError):
                market = None
            if market is not None:
                prices = {**prices, **market.prices}
                prices_as_of = market.last_day.isoformat()
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise BrokenData(f"{JOURNAL_FILE_NAME} account check is broken: {type(error).__name__}") from None
    cash = sum((b.cash for b in snapshot.balances if b.currency is Currency.KRW), _ZERO)
    available = sum((b.available for b in snapshot.balances if b.currency is Currency.KRW), _ZERO)
    positions: list[dict[str, Any]] = []
    domestic: list[dict[str, Any]] = []
    if snapshot.mode is not AccountMode.PAPER:
        us_paper_folder = None
    holdings: Decimal | None = _ZERO
    missing = []
    for position in sorted(snapshot.positions, key=lambda p: p.instrument.symbol):
        instrument = position.instrument
        price = prices.get(instrument)
        cost_basis = position.average_price * position.quantity * instrument.multiplier
        if price is None:
            value = profit = rate = None
            missing.append(instrument.symbol)
        else:
            value = position.quantity * price * instrument.multiplier
            profit = value - cost_basis
            rate = None if cost_basis == 0 else (profit / cost_basis).quantize(Decimal("0.0000001"))
        if instrument.currency is Currency.KRW and holdings is not None:
            holdings = None if value is None else holdings + value
        row = {
            "symbol": instrument.symbol,
            "name": (names or {}).get(instrument.symbol),
            "asset_class": instrument.asset_class.value,
            "quantity": plain(position.quantity),
            "average_price": plain(position.average_price),
            "price": plain(price),
            "value": plain(value),
            "profit": plain(profit),
            "profit_rate": plain(rate),
        }
        positions.append(row)
        if us_paper_folder is not None and instrument.market is Market.KR and instrument.currency is Currency.KRW:
            domestic.append({
                "market": "KR", "name": row["name"], "symbol": row["symbol"], "exchange": None,
                "quantity": row["quantity"], "currency": "KRW", "value": row["value"],
            })
    response: dict[str, Any] = {
        "status": "ok",
        "as_of": snapshot.taken_at.isoformat(),
        "problem": None if not missing else f"no price for {', '.join(missing)}",
        "mode": snapshot.mode.value,
        "equity": plain(None if holdings is None else cash + holdings),
        "cash": plain(cash),
        "available_cash": plain(available),
        "holdings_value": plain(holdings),
        "prices_as_of": prices_as_of,
        "positions": positions,
    }
    if us_paper_folder is not None:
        market_snapshot = _market_snapshot(us_paper_folder, domestic, cash, holdings)
        if market_snapshot is not None:
            response["market_snapshot"] = market_snapshot
    return response


def _market_snapshot(
    folder: Path, domestic: list[dict[str, Any]], cash: Decimal, holdings: Decimal | None
) -> dict[str, Any] | None:
    from roboframework.trading.paper_holdings import read_us_paper_holdings, read_usd_krw_rate

    positions = list(domestic)
    us_as_of = usd_value = None
    try:
        saved = read_us_paper_holdings(folder)
    except (OSError, TypeError, ValueError, ArithmeticError):
        us_status = "broken"
    else:
        if saved is None:
            return None
        us_status = "ok"
        us_as_of = saved.finished_at.isoformat()
        values = []
        for item in sorted(saved.positions, key=lambda p: (p.exchange, p.symbol)):
            positions.append({
                "market": "US", "name": item.name, "symbol": item.symbol,
                "exchange": "NASDAQ" if item.exchange == "NASD" else item.exchange,
                "quantity": plain(item.quantity), "currency": "USD", "value": plain(item.value_usd),
            })
            if item.value_usd is not None:
                values.append(item.value_usd)
        if len(values) == len(saved.positions):
            # Keep the sum exact for the bounded whole and fractional input strings.
            with localcontext(prec=132):
                usd_value = plain(sum(values, _ZERO))
    try:
        fx = read_usd_krw_rate(folder)
    except (OSError, TypeError, ValueError, ArithmeticError):
        fx = None
    snapshot: dict[str, Any] = {
        "us_status": us_status,
        "us_as_of": us_as_of,
        "usd_krw_rate": None if fx is None else plain(fx.krw_per_usd),
        "balances": [
            {"currency": "KRW", "cash": plain(cash), "holdings_value": plain(holdings)},
            {"currency": "USD", "cash": None, "holdings_value": usd_value},
        ],
        "positions": positions,
    }
    if fx is not None:
        snapshot["usd_krw_as_of"] = fx.as_of.isoformat()
        snapshot["usd_krw_source"] = fx.source
    return snapshot


def empty_account() -> dict[str, Any]:
    """계좌 응답의 빈 모양.

    @doc: knowledge/semantic/design/EngineApi.md#22-get-v1account
    """
    return {
        "status": "empty",
        "as_of": None,
        "problem": None,
        "mode": None,
        "equity": None,
        "cash": None,
        "available_cash": None,
        "holdings_value": None,
        "prices_as_of": None,
        "positions": [],
    }


def _journal_prices(records: list[dict[str, Any]], run: str | None) -> tuple[dict[Instrument, Decimal], str | None]:
    days = {r["run"]: r["day"] for r in records if r["type"] == "run_started"}
    chosen = None
    for record in records:
        if record["type"] == "account_state" and (run is None or record.get("run") == run):
            chosen = record
    if chosen is None and run is not None:
        return _journal_prices(records, None)
    if chosen is None:
        return {}, None
    prices = {
        decode_instrument(item["instrument"]): Decimal(item["value"])
        for item in chosen["state"].get("last_prices", [])
    }
    return prices, days.get(chosen.get("run"))


def targets_latest(
    targets_dir: Path | None, names: Mapping[str, str] | None = None, *, account: AccountMode | None = None,
) -> dict[str, Any]:
    """목표 폴더에서 날짜가 가장 늦은 목표 파일(2.3).

    @doc: knowledge/semantic/design/EngineApi.md#23-get-v1targetslatest
    """
    files: list[str] = []
    try:
        if targets_dir is not None and targets_dir.is_dir():
            files = sorted(p.name for p in targets_dir.iterdir() if _TARGET_NAME.fullmatch(p.name))
    except OSError:
        return {**empty_targets(), "status": "broken", "problem": "the targets folder cannot be read"}
    if not files:
        return empty_targets()
    name = files[-1]
    try:
        document = json.loads((targets_dir / name).read_text(encoding="utf-8"))  # type: ignore[operator]
        mode, _ = validate_target_header(document)
        if account is not None and mode is not account:
            raise BrokenData(f"{name} belongs to another account")
        target = document["target"]
        weights = [
            {
                "symbol": item["symbol"],
                "name": (names or {}).get(item["symbol"]),
                "asset_class": item["asset_class"],
                "weight": plain(Decimal(item["weight"])),
            }
            for item in sorted(target["weights"], key=lambda item: item["symbol"])
        ]
        allocation = document.get("allocation")
        portfolios: list[dict[str, Any]] = []
        portfolio_cash = trial = None
        if isinstance(allocation, dict):
            raw = allocation.get("weights") or {}
            pairs = raw.items() if isinstance(raw, dict) else ((i["portfolio"], i["weight"]) for i in raw)
            portfolios = [{"name": str(k), "weight": plain(Decimal(v))} for k, v in sorted(pairs)]
            portfolio_cash = None if allocation.get("cash") is None else plain(Decimal(allocation["cash"]))
            trial = allocation.get("trial")
        attempt = document.get("attempt")
        return {
            "status": "ok",
            "as_of": document.get("created_at"),
            "problem": None,
            "day": document["day"],
            "close_day": document.get("close_day"),
            "attempt": attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else None,
            "weights": weights,
            "cash": plain(Decimal(target["cash"])),
            "portfolios": portfolios,
            "portfolio_cash": portfolio_cash,
            "allocation_trial": trial if isinstance(trial, int) and not isinstance(trial, bool) else None,
        }
    except BrokenData as error:
        return {**empty_targets(), "status": "broken", "problem": str(error)}
    except TargetsError:
        return {**empty_targets(), "status": "broken", "problem": f"{name} is not a valid roboframework.daily-targets file"}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError, ArithmeticError,
            AttributeError, RecursionError) as error:
        return {**empty_targets(), "status": "broken", "problem": f"{name} cannot be read: {type(error).__name__}"}


def empty_targets() -> dict[str, Any]:
    """목표 응답의 빈 모양.

    @doc: knowledge/semantic/design/EngineApi.md#23-get-v1targetslatest
    """
    return {
        "status": "empty",
        "as_of": None,
        "problem": None,
        "day": None,
        "close_day": None,
        "attempt": None,
        "weights": [],
        "cash": None,
        "portfolios": [],
        "portfolio_cash": None,
        "allocation_trial": None,
    }


def orders(
    records: list[dict[str, Any]], start: date, end: date, names: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """기간 안의 주문과 위험 관리가 막은 주문(2.4).

    @doc: knowledge/semantic/design/EngineApi.md#24-get-v1ordersfrom2026-12-01to2026-12-28
    """
    base = {"from": start.isoformat(), "to": end.isoformat()}
    table = names or {}
    try:
        days = {r["run"]: date.fromisoformat(r["day"]) for r in records if r["type"] == "run_started"}
        placed = {r["client_order_id"]: r["order"] for r in records if r["type"] == "placed"}
        failed = {r["client_order_id"] for r in records if r["type"] == "place_failed"}
        fills = _fills(records)
        items = []
        for record in records:
            kind = record["type"]
            if kind == "submitting":
                request = record["request"]
                client = request["client_order_id"]
                order = placed.get(client)
                result = "placed" if order else "place_failed" if client in failed else "unknown"
                items.append(_order_item(record, days, result, order, [], record["at"], fills.get(client), table))
            elif kind == "decision" and not record["approved"]:
                reasons = [r["reason"] for r in record.get("rejections", [])]
                items.append(_order_item(record, days, "rejected", None, reasons, None, None, table))
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise BrokenData(f"{JOURNAL_FILE_NAME} orders are broken: {type(error).__name__}") from None
    chosen = [item for item in items if start <= date.fromisoformat(item["day"]) <= end]
    chosen.sort(key=lambda item: (item["day"], item["client_order_id"]), reverse=True)
    return {
        "status": "ok" if chosen else "empty",
        "as_of": records[-1]["at"] if records and chosen else None,
        "problem": None,
        **base,
        "orders": chosen,
    }


def _fills(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for record in records:
        if record["type"] == "fill":
            # trading과 같이 (날짜, 증권사 주문 번호)로 묶는다. 번호는 날마다 새로 매겨질 수 있다.
            latest[(record["client_order_id"], record["day"], record["order_id"])] = record
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (client, _, _), record in latest.items():
        grouped[client].append(record)
    result = {}
    for client, lines in grouped.items():
        quantity = sum((Decimal(r["filled_quantity"]) for r in lines), _ZERO)
        amount = sum((Decimal(r["filled_quantity"]) * Decimal(r["average_price"]) for r in lines), _ZERO)
        result[client] = {
            "filled_quantity": quantity,
            "average_price": None if quantity == 0 else (amount / quantity).quantize(Decimal("0.01")),
            "filled_as_of": max(r["at"] for r in lines),
        }
    return result


def _order_item(
    record: dict[str, Any],
    days: dict[str, date],
    result: str,
    order: dict[str, Any] | None,
    reasons: list[str],
    submitted_at: str | None,
    fill: dict[str, Any] | None,
    names: Mapping[str, str],
) -> dict[str, Any]:
    request = record["request"]
    run = record.get("run")
    day = days.get(run) or _seoul_day(record["at"])
    return {
        "client_order_id": request["client_order_id"],
        "run_id": run,
        "day": day.isoformat(),
        "symbol": request["instrument"]["symbol"],
        "name": names.get(request["instrument"]["symbol"]),
        "side": request["side"],
        "quantity": plain(Decimal(request["quantity"])),
        "order_type": request["order_type"],
        "limit_price": None if request.get("limit_price") is None else plain(Decimal(request["limit_price"])),
        "order_value": None if record.get("value") is None else plain(Decimal(record["value"])),
        "result": result,
        "broker_status": None if order is None else order["status"],
        "submitted_at": submitted_at,
        "reasons": reasons,
        "filled_quantity": "0" if fill is None else plain(fill["filled_quantity"]),
        "average_price": None if fill is None else plain(fill["average_price"]),
        "filled_as_of": None if fill is None else fill["filled_as_of"],
    }


def history(records: list[dict[str, Any]], start: date, end: date) -> dict[str, Any]:
    """날마다의 평가액과 입출금(2.5).

    @doc: knowledge/semantic/design/EngineApi.md#25-get-v1historyfrom2026-12-01to2026-12-28
    """
    base = {"from": start.isoformat(), "to": end.isoformat()}
    try:
        view = view_records(records)
        runs: dict[str, dict[str, Any]] = {}
        transfers = []
        for record in records:
            kind, run = record["type"], record.get("run")
            if kind == "run_started":
                runs[run] = {"day": record["day"], "finished": False, "after": None, "prices": None}
            elif kind == "run_finished" and run in runs:
                runs[run]["finished"] = True
            elif kind == "snapshot" and run in runs and record.get("phase") == "after":
                runs[run]["after"] = record["snapshot"]
            elif kind == "account_state" and run in runs:
                runs[run]["prices"] = record["state"].get("last_prices", [])
            elif kind == "transfer":
                day = _seoul_day(record["at"])
                if start <= day <= end:
                    transfers.append(
                        {"day": day.isoformat(), "amount": plain(Decimal(record["amount"])), "note": record.get("note", "")}
                    )
        last: dict[str, dict[str, Any]] = {}
        for info in runs.values():
            if info["finished"]:
                last[info["day"]] = info
        days = []
        for day, info in sorted(last.items()):
            if not start <= date.fromisoformat(day) <= end or info["after"] is None or info["prices"] is None:
                continue
            value = _valuation(info["after"], info["prices"])
            if value is not None:
                days.append({"day": day, **value})
    except JournalError as error:
        raise BrokenData(str(error)) from None
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise BrokenData(f"{JOURNAL_FILE_NAME} history is broken: {type(error).__name__}") from None
    if not view.adopted:
        return {"status": "empty", "as_of": None, "problem": None, **base, "baseline_equity": None,
                "days": [], "transfers": []}
    return {
        "status": "ok" if days or transfers else "empty",
        "as_of": days[-1]["taken_at"] if days else None,
        "problem": None,
        **base,
        "baseline_equity": plain(view.baseline_equity),
        "days": days,
        "transfers": transfers,
    }


def _valuation(after: dict[str, Any], prices: list[dict[str, Any]]) -> dict[str, Any] | None:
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
    return {
        "equity": plain(cash + holdings),
        "cash": plain(cash),
        "holdings_value": plain(holdings),
        "taken_at": snapshot.taken_at.isoformat(),
    }


def safety(settings_path: Path | None, records: list[dict[str, Any]] | None, now: datetime,
           journal_problem: str | None = None) -> dict[str, Any]:
    """긴급 정지와 오늘 한도 사용(2.6). records가 None이면 기록이 깨진 것이다.

    @doc: knowledge/semantic/design/EngineApi.md#26-get-v1safety
    """
    today = now.astimezone(_SEOUL).date()
    response: dict[str, Any] = {
        "status": "ok",
        "as_of": now.isoformat(),
        "problem": None,
        "halted": True,
        "halt": None,
        "settings_ok": False,
        "today": today.isoformat(),
        "limits": None,
        "used": None,
    }
    if settings_path is None:
        # API가 매매 쪽의 설정을 모르므로 정지 여부도 모른다(null).
        problem = "ROBOFRAMEWORK_RISK_SETTINGS is not set for the engine api, so whether trading is halted is unknown"
        return {**response, "status": "broken", "halted": None, "problem": problem}
    try:
        settings = load_settings(settings_path)
    except RiskSettingsError as error:
        problem = f"risk settings cannot be used ({_short(str(error))}); every order is refused"
        return {**response, "status": "broken", "problem": problem}
    response["settings_ok"] = True
    response["limits"] = _limits(settings.limits)
    # 볼 수 없으면 None(모름)이다. 정지 요청이 실패했는데 정지 중이라고 답하지 않는다.
    response["halted"] = halt_state(settings.halt_file)
    response["halt"] = halt_info(settings.halt_file) if response["halted"] else None
    if records is None:
        return {**response, "status": "broken", "problem": journal_problem}
    try:
        response["used"] = _used(records, today)
    except JournalError as error:
        return {**response, "status": "broken", "problem": str(error)}
    return response


def _limits(limits: RiskLimits) -> dict[str, Any]:
    return {
        "max_daily_loss": plain(limits.max_daily_loss),
        "max_total_loss": plain(limits.max_total_loss),
        "max_order_value": plain(limits.max_order_value),
        "max_daily_order_value": plain(limits.max_daily_order_value),
        "max_position_weight": plain(limits.max_position_weight),
        "max_daily_order_count": limits.max_daily_order_count,
        "max_price_deviation": plain(limits.max_price_deviation),
    }


def _used(records: list[dict[str, Any]], today: date) -> dict[str, Any]:
    view = view_records(records)
    value, count = view.ordered_today(today)
    return {
        "ordered_value_today": plain(value),
        "order_count_today": count,
        "day_start_equity": plain(view.day_start_equity(today)),
        "baseline_equity": plain(view.baseline_equity),
    }


def halt_info(halt_file: Path) -> dict[str, Any] | None:
    """긴급 정지 파일의 halted_at과 reason. JSON이 아니면 note에 앞 200자.

    @doc: knowledge/semantic/design/EngineApi.md#26-get-v1safety
    """
    note = read_halt_note(halt_file)
    if note is None:
        return None
    try:
        content = json.loads(note)
        if isinstance(content, dict):
            return {"halted_at": content.get("halted_at"), "reason": content.get("reason")}
    except json.JSONDecodeError:
        pass
    return {"halted_at": None, "reason": None, "note": note[:_NOTE_LIMIT]}


def _short(text: str) -> str:
    return text.splitlines()[0][:_NOTE_LIMIT] if text else ""
