"""주문 구성 요소 명령줄: adopt, transfer, run, status, sync, sign-in, sign-out, check-session, auto.

@doc: knowledge/semantic/design/EngineTrading.md#9-명령
"""

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.accounts import AccountError, AccountFailure, SupabaseAuth
from roboframework.allocation import CostModel, KisCostModel
from roboframework.broker import BrokerClient, BrokerError
from roboframework.market import Currency
from roboframework.risk import RiskGate, RiskSettingsError
from roboframework.services.collection_settings import data_dir_from_env
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import AutoSwitchError, read_auto_switch, set_auto_switch
from roboframework.trading.fills import FillReport, record_fills
from roboframework.trading.history import PostgrestClient, SyncError, SyncSummary, sync_history
from roboframework.trading.journal import JournalError, JournalLockedError, OrderJournal
from roboframework.trading.member import require_email, sign_in_member, sign_out_member
from roboframework.trading.session_keeper import (
    SessionCheck,
    SessionStatus,
    keep_session,
    password_stamp,
    stored_credentials,
)
from roboframework.trading.owner import OwnerError, check_owner
from roboframework.trading.prices import MarketView, StalePricesError, read_market
from roboframework.trading.results import (
    EXIT_OK,
    EXIT_STOPPED,
    EXIT_USAGE,
    exit_code_for,
    result_record,
    write_result,
)
from roboframework.trading.runner import OrderRunner, RunResult, record_transfer
from roboframework.trading.adjust import AdjustError, file_sha256, load_adjust_file
from roboframework.trading.preview import preview_record, write_preview
from roboframework.trading.targets import TargetsError, load_target_file

_SEOUL = ZoneInfo("Asia/Seoul")
BrokerFactory = Callable[[AccountPaths, MarketView], BrokerClient]


class _UsageError(Exception):
    pass


def _default_broker(paths: AccountPaths, market: MarketView) -> BrokerClient:
    from roboframework.broker.kis import KisPaperBroker

    return KisPaperBroker.from_env(
        token_path=paths.token_file,
        order_journal_path=paths.broker_orders_file,
        instrument_for=market.instrument_for,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    broker_factory: BrokerFactory | None = None,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
    lookup: Callable[[str], str | None] | None = None,
    password_prompt: Callable[[str], str] | None = None,
) -> int:
    """명령을 해석해 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineTrading.md#9-명령
    """
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    now = clock or (lambda: datetime.now(UTC))
    try:
        if args.command == "run" and args.preview_out is not None and not args.dry_run:
            raise _UsageError("--preview-out needs --dry-run")
        if args.command == "run" and args.adjust_sha256 is not None and args.adjust is None:
            raise _UsageError("--adjust-sha256 needs --adjust")
        if args.command == "run" and args.adjust is not None and args.adjust_sha256 is None and not args.dry_run:
            raise _UsageError("--adjust needs --adjust-sha256 of the approved file unless --dry-run")
        paths = AccountPaths.from_env(env)
        if args.command == "transfer":
            record_transfer(OrderJournal(paths.folder), _amount(args.amount, "--amount"), at=now(), note=args.note)
            print(f"recorded transfer {args.amount}")
            return EXIT_OK
        if args.command == "status":
            return _status(paths, env, now())
        if args.command == "auto":
            return _auto(paths, args, now())
        if args.command == "fills":
            return _fills(paths, env, args, now, broker_factory or _default_broker)
        if args.command == "compare":
            return _compare(paths, env, args, now)
        if args.command in ("sync", "sign-in", "sign-out", "check-session"):
            return _account_command(args, paths, env, http=http, lookup=lookup, prompt=password_prompt, now=now)
        market = read_market(_data_dir(env), now().astimezone(_SEOUL).date())
        cost_model = KisCostModel.bankis()
        runner = OrderRunner(
            broker=(broker_factory or _default_broker)(paths, market),
            gate=RiskGate.from_env(env),
            journal=OrderJournal(paths.folder),
            cost_model=cost_model,
            clock=now,
            auto_switch=lambda: read_auto_switch(paths),
        )
        if args.command == "adopt":
            return _adopt(runner, paths, market, args)
        return _run(runner, paths, market, args, now, cost_model)
    except (_UsageError, TargetsError, AdjustError, RiskSettingsError, ValueError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except (StalePricesError, BrokerError, JournalError, JournalLockedError) as error:
        print(f"stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_STOPPED


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.trading")
    commands = parser.add_subparsers(dest="command", required=True)
    adopt = commands.add_parser("adopt", help="accept the broker account as the known account")
    adopt.add_argument("--baseline", help="baseline equity in won")
    adopt.add_argument("--note", default="")
    transfer = commands.add_parser("transfer", help="record a deposit (+) or withdrawal (-)")
    transfer.add_argument("--amount", required=True)
    transfer.add_argument("--note", default="")
    run = commands.add_parser("run", help="run one daily order round")
    run.add_argument("--targets", required=True)
    run.add_argument("--name", default="daily")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--preview-out", help="with --dry-run, write the order preview JSON here")
    run.add_argument("--adjust", help="order adjust file that only lowers buys (roboframework.order-adjust)")
    run.add_argument("--adjust-sha256", help="SHA-256 of the approved adjust file (needed with --adjust unless --dry-run)")
    commands.add_parser("status", help="show the journal state without calling the broker")
    fills = commands.add_parser("fills", help="add the broker's fills of a day to the journal")
    fills.add_argument("--date", help="exchange date YYYY-MM-DD (default: today in Seoul)")
    compare = commands.add_parser("compare", help="compare the journal's fills with the backtest fill model")
    period = compare.add_mutually_exclusive_group(required=True)
    period.add_argument("--date", help="exchange date YYYY-MM-DD: one row per order")
    period.add_argument("--month", help="month YYYY-MM: rows of every run day and the calibration summary")
    sync = commands.add_parser("sync", help="upload the journal to the Supabase trading history")
    sync.add_argument("--alias", required=True)
    sign_in = commands.add_parser("sign-in", help="sign in to the member account (asks the password)")
    sign_in.add_argument("--email", required=True)
    commands.add_parser("sign-out", help="sign out of the member account")
    check = commands.add_parser("check-session", help="check the member session; renew or sign in again if needed")
    check.add_argument("--json", action="store_true", help='print {"status": ..., "detail": ...}')
    auto = commands.add_parser("auto", help="turn the daily auto trading on or off, or show it")
    auto.add_argument("action", choices=("on", "off", "status"))
    auto.add_argument("--reason", help="why (up to 200 characters)")
    return parser


def _auto(paths: AccountPaths, args: argparse.Namespace, now: datetime) -> int:
    if args.action == "status":
        if args.reason is not None:
            raise _UsageError("--reason is only for on and off")
        switch = read_auto_switch(paths)
    else:
        try:
            switch = set_auto_switch(
                paths, enabled=args.action == "on", by="command", reason=args.reason, at=now
            )
        except AutoSwitchError as error:
            print(f"stopped: {error.code}: {error}", file=sys.stderr)
            return EXIT_STOPPED
    print(f"auto trading: {'on' if switch.enabled else 'off'}")
    print(f"changed at: {'-' if switch.changed_at is None else switch.changed_at.isoformat()}")
    print(f"changed by: {switch.changed_by or '-'}")
    print(f"reason: {switch.reason or '-'}")
    if switch.problem is not None:
        print(f"problem: {switch.problem}")
    print("emergency halt is separate and was not changed")
    return EXIT_OK


def _amount(text: str, name: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _UsageError(f"{name} must be a number, got {text!r}") from None
    if not value.is_finite():
        raise _UsageError(f"{name} must be finite")
    return value


def _data_dir(env: Mapping[str, str]) -> Path:
    try:
        return data_dir_from_env(env)
    except ValueError as error:
        raise _UsageError(str(error)) from None


def _adopt(runner: OrderRunner, paths: AccountPaths, market: MarketView, args: argparse.Namespace) -> int:
    baseline = None if args.baseline is None else _amount(args.baseline, "--baseline")
    try:
        snapshot = runner.adopt(prices=market.prices, baseline_equity=baseline, note=args.note)
    except ValueError as error:
        print(f"stopped: adopt refused: {error}", file=sys.stderr)
        return EXIT_STOPPED
    cash = sum((b.cash for b in snapshot.balances if b.currency is Currency.KRW), Decimal(0))
    view = OrderJournal(paths.folder).view()
    print(f"adopted: {len(snapshot.positions)} holdings, KRW cash {cash}")
    print(f"baseline equity: {view.baseline_equity}")
    return EXIT_OK


def _run(
    runner: OrderRunner,
    paths: AccountPaths,
    market: MarketView,
    args: argparse.Namespace,
    now: Callable[[], datetime],
    cost_model: CostModel,
) -> int:
    day = now().astimezone(_SEOUL).date()
    target = load_target_file(Path(args.targets), market, day=day)
    adjust = None
    if args.adjust is not None:
        # 조정 파일은 그날의 것이고 이 목표 파일로 만든 미리 보기에서 나온 것이어야 한다.
        adjust = load_adjust_file(
            Path(args.adjust),
            day=day,
            targets_sha256=file_sha256(Path(args.targets)),
            expected_sha256=args.adjust_sha256,
        )
    preview = None if args.preview_out is None else Path(args.preview_out)
    if preview is not None:
        # 남은 파일이 이번 시험 회차의 것으로 읽히지 않게 먼저 지운다.
        preview.unlink(missing_ok=True)
    result = runner.run_once(
        target=target.target, prices=market.prices, run_name=args.name, dry_run=args.dry_run, adjust=adjust
    )
    code = exit_code_for(result)
    if not result.dry_run:
        write_result(paths, result_record(result, at=now(), exit_code=code))
    _print_result(result, code, market)
    if preview is not None:
        record = preview_record(
            result,
            target=target,
            day=day,
            price_day=market.last_day,
            prices=market.prices,
            cost_model=cost_model,
        )
        if record is not None:
            try:
                write_preview(preview, record)
            except OSError as error:
                print(f"error: cannot write preview {preview}: {type(error).__name__}", file=sys.stderr)
                return EXIT_STOPPED
    return code


def _print_result(result: RunResult, code: int, market: MarketView) -> None:
    label = " (dry run)" if result.dry_run else ""
    print(f"run {result.run_id}: {result.status.value}{label}, exit code {code}")
    print(f"prices from {market.last_day}")
    if result.message:
        print(f"message: {result.message}")
    for issue in result.issues:
        symbol = "-" if issue.instrument is None else issue.instrument.symbol
        print(f"issue {issue.kind.value} {symbol}: {issue.detail}")
    for decision in result.decisions:
        request = decision.request
        verdict = "approved" if decision.approved else "rejected " + ",".join(
            r.reason.value for r in decision.rejections
        )
        print(f"order {request.client_order_id} {request.side.value} {request.instrument.symbol} {request.quantity}: {verdict}")
        for rejection in decision.rejections:
            print(f"  {rejection.detail}")
    for order in result.orders:
        print(f"placed {order.request.client_order_id} as {order.order_id}: {order.status.value}")
    if result.adjusted is not None:
        for change in result.adjusted.changes:
            print(f"adjusted buy {change.symbol}: {change.before} -> {change.after}")


def _status(paths: AccountPaths, env: Mapping[str, str], now: datetime) -> int:
    view = OrderJournal(paths.folder).view()
    today = now.astimezone(_SEOUL).date()
    value, count = view.ordered_today(today)
    try:
        halted = "yes" if RiskGate.from_env(env).is_halted() else "no"
    except RiskSettingsError:
        halted = "unknown"
    last_status = None if view.last_run is None else view.runs.get(view.last_run)
    print(f"account folder: {paths.folder}")
    print(f"adopted: {'yes' if view.adopted else 'no'}")
    print(f"baseline equity: {view.baseline_equity}")
    print(f"day start equity ({today}): {view.day_start_equity(today)}")
    print(f"ordered today: {value} in {count} orders")
    print(f"last run: {view.last_run} {last_status or 'unfinished' if view.last_run else ''}".rstrip())
    if view.last_error:
        print(f"last error: {view.last_error}")
    if view.unfinished:
        print(f"unfinished runs: {', '.join(view.unfinished)}")
    print(f"emergency halt: {halted}")
    switch = read_auto_switch(paths)
    print(f"auto trading: {'on' if switch.enabled else 'off'}" + (f" ({switch.problem})" if switch.problem else ""))
    return EXIT_OK


def _account_command(
    args: argparse.Namespace,
    paths: AccountPaths,
    env: Mapping[str, str],
    *,
    http: Callable[[HttpRequest], HttpResponse] | None,
    lookup: Callable[[str], str | None] | None,
    prompt: Callable[[str], str] | None,
    now: Callable[[], datetime],
) -> int:
    seen: dict[str, str | None] = {}

    def capture(name: str) -> str | None:
        if lookup is None:
            from roboframework.secrets import get_secret

            seen[name] = get_secret(name)
        else:
            seen[name] = lookup(name)
        return seen[name]

    try:
        target = paths.session_file(env)

        def make_auth(session_path: Path) -> SupabaseAuth:
            return SupabaseAuth.from_env(session_path=session_path, lookup=capture, environ=env, http=http)

        if args.command in ("check-session", "sync"):

            def secret(name: str) -> str | None:
                if lookup is not None:
                    return lookup(name)
                from roboframework.secrets import get_secret

                return get_secret(name, environ=env)

            check = keep_session(
                paths,
                make_auth,
                target,
                credentials=lambda: stored_credentials(secret),
                password_stamp=lambda: password_stamp(env),
                at=now(),
                ask_server=args.command == "check-session",
            )
            if args.command == "check-session":
                return _print_session(check, as_json=args.json)
            if check.status is SessionStatus.NOT_CONFIGURED:
                print(f"error: {check.detail}", file=sys.stderr)
                return EXIT_USAGE
            if not check.status.usable:
                print(f"stopped: {check.status.value}: {check.detail}", file=sys.stderr)
                return EXIT_STOPPED
            if check.status is not SessionStatus.OK:
                print(f"session: {check.status.value}")
        auth = make_auth(target)
        if args.command == "sign-in":
            try:
                require_email(args.email)
            except ValueError as error:
                print(f"error: {error}", file=sys.stderr)
                return EXIT_USAGE
            password = (prompt or getpass.getpass)("password: ")
            signed = sign_in_member(paths, make_auth, target, args.email, password, at=now())
            print("signed in")
            if signed.owner_newly_bound:
                print("this member now owns the account folder")
            return EXIT_OK
        if args.command == "sign-out":
            # 세션을 지우기 전에 그 회원을 주인으로 정한다. 정하지 못하면 OwnerError로 로그아웃하지 않는다.
            sign_out_member(paths, auth, target, at=now())
            print("signed out")
            return EXIT_OK
        member = auth.session_user()
        if member is not None:
            check_owner(paths, member.id, at=now())
        client = PostgrestClient(
            url=env["SUPABASE_URL"].strip(),
            publishable_key=str(seen["SUPABASE_PUBLISHABLE_KEY"]).strip(),
            access_token=auth.access_token,
            http=http,
        )
        summary = sync_history(paths, alias=args.alias, client=client)
    except AccountError as error:
        if error.kind is AccountFailure.CONFIG:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_USAGE
        hint = (
            " (run sign-in first)"
            if error.kind in (AccountFailure.NOT_SIGNED_IN, AccountFailure.SESSION_EXPIRED)
            else ""
        )
        print(f"stopped: {error.kind.value}: {error}{hint}", file=sys.stderr)
        return EXIT_STOPPED
    except SyncError as error:
        print(f"stopped: {error} (run sync again to continue)", file=sys.stderr)
        return EXIT_STOPPED
    except OwnerError as error:
        print(f"stopped: {error}", file=sys.stderr)
        return EXIT_STOPPED
    return _print_summary(summary)


def _print_session(check: SessionCheck, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"status": check.status.value, "detail": check.detail}))
    else:
        print(f"{check.status.value}: {check.detail}")
    return EXIT_OK if check.status.usable else EXIT_STOPPED


def _print_summary(summary: SyncSummary) -> int:
    for table, count in summary.added.items():
        print(f"{table}: added {count}, already there {summary.existing.get(table, 0)}")
    for day in summary.unvalued:
        print(f"no valuation for {day} (no account check after the run, or a held price is missing)")
    for client_order_id in summary.fills_waiting:
        print(f"fills of {client_order_id} wait until the order is uploaded")
    for warning in summary.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    for run_id, reason in summary.skipped:
        print(f"skipped run {run_id}: {reason}", file=sys.stderr)
    return EXIT_STOPPED if summary.skipped else EXIT_OK


def _fills(
    paths: AccountPaths,
    env: Mapping[str, str],
    args: argparse.Namespace,
    now: Callable[[], datetime],
    broker_factory: BrokerFactory,
) -> int:
    today = now().astimezone(_SEOUL).date()
    try:
        day = today if args.date is None else date.fromisoformat(args.date)
    except ValueError:
        raise _UsageError(f"--date must be YYYY-MM-DD, got {args.date!r}") from None
    try:
        market = read_market(_data_dir(env), today)
    except (_UsageError, StalePricesError):
        # 체결은 우리 주문의 종목으로 적으므로 최근가가 없어도 된다.
        market = MarketView(last_day=today)
    report = record_fills(
        OrderJournal(paths.folder),
        broker_factory(paths, market),
        day=day,
        cost_model=KisCostModel.bankis(),
        at=now(),
    )
    return _print_fills(report, day)


def _compare(
    paths: AccountPaths,
    env: Mapping[str, str],
    args: argparse.Namespace,
    now: Callable[[], datetime],
) -> int:
    """`compare`: 주문 기록과 저장된 일봉만 읽어 견줌 줄(하루)이나 한 달의 보정 판단을 JSON으로 출력한다.
    증권사와 계좌를 부르지 않고 기록을 잠그지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    from roboframework.storage.daily_bars import DailyBarError
    from roboframework.storage.files import StorageError

    records = OrderJournal(paths.folder).records()
    try:
        return _compare_records(records, env, args)
    except _UsageError:
        raise
    except (DailyBarError, StorageError) as error:
        # 저장된 일봉을 읽지 못한 것은 일지의 탓이 아니다. 멈춤(1)이지만 망가진 기록으로 적지 않는다.
        print(f"stopped: {type(error).__name__}: stored daily bars cannot be read", file=sys.stderr)
        return EXIT_STOPPED
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        # 줄의 모양이 틀린 기록은 입력 오류(2)가 아니라 망가진 기록(1)이다.
        raise JournalError(f"journal line has an unexpected shape: {type(error).__name__}") from None


def _compare_records(records: list[dict], env: Mapping[str, str], args: argparse.Namespace) -> int:
    """`compare`의 몸통: 날을 고르고 일봉을 읽어 견줌을 출력한다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    from datetime import timedelta

    from roboframework.market import Market
    from roboframework.storage import RawDailyBarStore
    from roboframework.trading.compare import compare_day, summarize

    run_days = sorted({date.fromisoformat(line["day"]) for line in records
                       if line.get("type") == "run_started" and isinstance(line.get("day"), str)})
    if args.date is not None:
        try:
            days = [date.fromisoformat(args.date)]
        except ValueError:
            raise _UsageError(f"--date must be YYYY-MM-DD, got {args.date!r}") from None
    else:
        try:
            first = date.fromisoformat(f"{args.month}-01")
        except ValueError:
            raise _UsageError(f"--month must be YYYY-MM, got {args.month!r}") from None
        days = [day for day in run_days if (day.year, day.month) == (first.year, first.month)]
        if not days:
            print(json.dumps({"month": args.month, "days": [], "summary": None, "missing": "no_run"}))
            return EXIT_OK
    symbols = sorted({line["request"]["instrument"]["symbol"] for line in records
                      if line.get("type") == "decision" and isinstance(line.get("request"), dict)})
    store = RawDailyBarStore(_data_dir(env))
    found = store.read_bars(Market.KR, days[0] - timedelta(days=14), days[-1], symbols) if symbols else {}
    bars = {instrument.symbol: series for instrument, series in found.items()}
    cost_model = KisCostModel.bankis()
    comparisons = [compare_day(records, bars, day, cost_model) for day in days]
    if args.date is not None:
        print(json.dumps(comparisons[0].to_document(), ensure_ascii=False))
        return EXIT_OK
    print(json.dumps({"month": args.month, "days": [item.to_document() for item in comparisons],
                      "summary": summarize(comparisons).to_document()}, ensure_ascii=False))
    return EXIT_OK


def _print_fills(report: FillReport, day: date) -> int:
    for line in report.written:
        if line["fee"] is None and line["tax"] is None:
            cost = f"estimated cost {line['estimated_cost']}"
        else:
            cost = f"fee {line['fee']} tax {line['tax']} (estimated {line['estimated_cost']})"
        print(
            f"fill {line['client_order_id']} ({line['order_id']}) {line['side']} {line['instrument']['symbol']}: "
            f"+{line['added_quantity']} to {line['filled_quantity']} at {line['average_price']}, {cost}"
        )
    print(f"fills of {day}: {len(report.written)} written, {report.unchanged} unchanged, {len(report.issues)} issues")
    for issue in report.issues:
        print(f"issue {issue.kind} {issue.order_id} {issue.symbol}: {issue.detail}", file=sys.stderr)
    return EXIT_STOPPED if report.issues else EXIT_OK
